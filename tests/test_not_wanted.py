"""One ignored item is enough for its family (2026-12-14): a mail thread brought one acceptance reply after
another; a reply was prepared for the first, left without acting, and the same kind of reply was prepared
for the next person minutes later. Now a skipped, dismissed or lapsed prepared action or suggestion marks
its family (same thread or subject, same kind of action, same counterpart group), and no further item of
that family is prepared or suggested, unless it asks him something directly, carries a deadline or money,
or comes from a new counterpart. Acting on the family later clears the mark; the console lists the marks
with an undo. Every name, address and thread here is made up."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.suggest_shape import shaped
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import routes
from inkbox_claude.gate import arrive, notwanted, prepare, settings
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import rows_model
from tests.test_prepare import manager  # noqa: F401 - the fixture

SUBJECT = "Re: Spring volunteer selection"
FIRST = {"key": "example-mail:m-1", "title": SUBJECT, "detail": "Sam Rivera <sam@river.example>"}
SECOND = {"key": "example-mail:m-2", "title": SUBJECT, "detail": "Lee Park <lee@parkmail.example>"}
THANKS = "Reply to {who} thanking them for accepting the volunteer spot."


def _act(item, who):
    return [{"key": item["key"], "verdict": "act", "kind": "reply", "task": THANKS.format(who=who)}]


def _prepare_first(m):
    rows = sg._rows(m.store, "SELECT id FROM tasks WHERE title=?", ("Prepared actions",))
    tid = rows[0]["id"] if rows else m.store.create_task("Prepared actions", [])["id"]
    req, _ = m.store.create_prepared_request(source="mail", item=FIRST, task=THANKS.format(who="Sam"), kind="reply",
                                             prompt="p", scopes=[], task_id=tid, limit=100)
    return req


def _prepared_keys(m):
    return {r["item_key"] for r in sg._rows(m.store, "SELECT item_key FROM prepared_actions")}


def test_a_family_is_the_thread_the_kind_of_action_and_its_people():
    fam = notwanted.family_of("mail", FIRST, "reply", THANKS.format(who="Sam"))
    assert fam["action"] == "reply:acknowledge" and fam["counterpart"] == "river.example"
    assert fam["conversation"] == notwanted.family_of("mail", SECOND, "reply", "x")["conversation"]
    assert notwanted.action_of("reply", "Confirm the 3pm slot with Lee") == "reply:confirm"
    assert notwanted.action_of("rsvp", "Accept the invite") == "rsvp"
    # An item code cannot place in a conversation is never marked.
    assert notwanted.family_of("mail", {"key": "example-mail:m-9"}, "reply", "x")["family"] == ""


def test_one_skipped_reply_stops_the_next_one_in_the_same_thread(manager):
    req = _prepare_first(manager)
    manager.store.set_state(req.id, "rejected")
    prepare.record(manager.store, req.id, "declined")              # Skip on its card
    marks = notwanted.active(manager.store)
    assert len(marks) == 1 and marks[0]["label"] == "Spring volunteer selection"
    assert marks[0]["action"] == "reply:acknowledge" and marks[0]["origin"] == "prepared declined"
    manager.execute = AsyncMock()
    # The filters of the one decision on arriving items hold it back (arrive.screen).
    asyncio.run(arrive.handle(manager, "mail", [SECOND], model=rows_model(_act(SECOND, "Lee"))))
    assert SECOND["key"] not in _prepared_keys(manager)
    manager.execute.assert_not_called()
    assert sg.arrivals(manager.store)[0]["outcome"] == "screened"
    assert notwanted.active(manager.store)[0]["held"] == 1


def test_letting_it_lapse_is_enough_too(manager):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "lapsed")
    assert notwanted.holds(manager.store, "mail", SECOND, "reply", THANKS.format(who="Lee")) is not None


@pytest.mark.parametrize("item, task", [
    ({**SECOND, "title": SUBJECT, "gist": "Happy to join. Which day should I come in?"}, THANKS.format(who="Lee")),
    ({**SECOND, "gist": "Accepted. The registration fee of $40 is due by Friday."}, THANKS.format(who="Lee")),
    ({**SECOND, "title": "Spring volunteer selection", "detail": "Ana Ruiz <ana@newgroup.example>"},
     THANKS.format(who="Ana")),
])
def test_a_direct_question_a_deadline_money_or_a_new_counterpart_still_comes_through(manager, item, task):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "declined")
    assert notwanted.holds(manager.store, "mail", item, "reply", task) is None


def test_another_kind_of_action_in_the_thread_is_its_own_family(manager):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "declined")
    assert notwanted.holds(manager.store, "mail", SECOND, "agent", "Build the volunteer roster page") is None


@pytest.mark.parametrize("act", ["taken", "drafted", "edit", "his request"])
def test_acting_on_the_family_clears_the_mark(manager, act):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "declined")
    later = req
    if act in ("taken", "drafted"):
        prepare.record(manager.store, later.id, act)
    elif act == "edit":
        notwanted.prepared_edited(manager.store, manager.store.get_request(later.id))
    else:
        assert notwanted.owner_asked(manager.store, "please reply to everyone on the spring volunteer selection thread") == 1
    assert notwanted.active(manager.store) == []
    assert notwanted.holds(manager.store, "mail", SECOND, "reply", THANKS.format(who="Lee")) is None


def test_the_owner_acting_through_his_own_request_is_noticed(manager):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "declined")
    assert notwanted.owner_asked(manager.store, "what is on my calendar tomorrow") == 0
    assert len(notwanted.active(manager.store)) == 1


# -- suggestions -------------------------------------------------------------------------------------

OFFER = {"kind": "reply", "title": "Thank Sam for accepting", "text": "Sam accepted the volunteer spot; I will draft a thank-you.",
         "task": "Draft a thank-you to Sam for accepting and show it to me.", "why": "Sam's reply",
         "refs": ["mail:example-mail:m-1"]}


def _model(items, calls):
    """The one decision answering a card with each offer, on the item it was asked about."""
    from tests.arrive_shape import decision, prompt_keys

    async def call(system, prompt):
        calls.append(prompt)
        keys = prompt_keys(prompt)
        return json.dumps({"items": [decision(k, "card" if items else "nothing",
                                              offer=items[0] if items else None) for k in keys]})
    return call


def _arrive(manager, item, model):
    out = asyncio.run(arrive.handle(manager, "mail", [dict(item)], model=model))
    return {"outcome": "sent" if out["cards"] else "quiet", "sent": out["cards"]}


def test_a_dismissed_suggestion_stops_its_family_and_a_yes_clears_it(manager, monkeypatch):
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")      # the offer cards themselves (tests/test_ready_card.py)
    settings.invalidate()
    calls = []
    out = _arrive(manager, FIRST, _model([OFFER], calls))
    sid = out["sent"][0]
    assert manager.store.get_request(sid).status["from_items"] == [{"source": "mail", "item": FIRST}]
    assert asyncio.run(sg.decide(manager, sid, "no"))["state"] == "dismissed"
    assert notwanted.active(manager.store)[0]["origin"] == "suggestion dismissed"
    again = _arrive(manager, SECOND, _model([OFFER], calls))
    assert again["outcome"] == "quiet" and sg.arrivals(manager.store)[0]["outcome"] == "screened"
    # A suggestion he lets lapse marks it the same way; one he takes clears it.
    notwanted.clear(manager.store, mark_id=notwanted.active(manager.store)[0]["id"], by="test")
    third = {**SECOND, "key": "example-mail:m-3", "detail": "Kim Lo <kim@lomail.example>"}
    out = _arrive(manager, third, _model([
        {**OFFER, "title": "Welcome Kim to the team", "text": "Kim joined the volunteer group; I will draft a welcome note.",
         "task": "Draft a welcome note to Kim Lo and show it to me.", "refs": ["mail:example-mail:m-3"]}], calls))
    assert out["outcome"] == "sent", out
    sg.expire_old(manager.store, older_than=-1)
    assert notwanted.active(manager.store)[0]["origin"] == "suggestion expired"
    fourth = {**SECOND, "key": "example-mail:m-4", "gist": "One question: when do we start?"}
    out = _arrive(manager, fourth, _model([{**OFFER, "title": "Answer the start date",
                                            "text": "I will answer when you start.",
                                            "task": "Draft the start date answer.", "refs": ["mail:example-mail:m-4"]}],
                                          calls))
    manager.execute = AsyncMock(return_value="")
    assert asyncio.run(sg.decide(manager, out["sent"][0], "yes"))["ok"]
    assert notwanted.active(manager.store) == []


# -- the console --------------------------------------------------------------------------------------

def test_the_console_lists_the_marks_with_an_undo(manager):
    req = _prepare_first(manager)
    prepare.record(manager.store, req.id, "declined")
    view = sg.console_view(manager.store)
    assert view["mode"] == "events" and view["times"] == []
    mark = view["not_wanted"][0]
    assert mark["label"] == "Spring volunteer selection" and mark["group"] == ["river.example"]

    async def run():
        app = web.Application()
        app["console.gateway"] = SimpleNamespace(sessions=manager)
        app.router.add_post("/console/api/suggestions/not-wanted/undo",
                            routes._endpoint(routes.post_not_wanted_undo, mutation=True))
        async with TestClient(TestServer(app)) as client:
            origin = f"http://{client.server.host}:{client.server.port}"
            res = await client.post("/console/api/suggestions/not-wanted/undo", json={"id": mark["id"]},
                                    headers={"Origin": origin})
            assert res.status == 200 and (await res.json())["not_wanted"] == []
            again = await client.post("/console/api/suggestions/not-wanted/undo", json={"id": mark["id"]},
                                      headers={"Origin": origin})
            assert again.status == 404
    asyncio.run(run())
    # Kept as cleared, never deleted.
    rows = notwanted._rows(manager.store, "SELECT cleared_by FROM not_wanted")
    assert [r["cleared_by"] for r in rows] == ["console undo"]
    assert notwanted.holds(manager.store, "mail", SECOND, "reply", THANKS.format(who="Lee")) is None
