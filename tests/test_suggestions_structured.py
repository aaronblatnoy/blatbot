"""Offers in one declared structure, received as one card (gate/suggestions.py, askcard.suggestion_card).

The one decision on arriving items (gate/arrive.py) is given each item as facts (who sent it and who they are to the
owner, when, its subject, what it says, whether it asks him directly, any deadline), must answer in the declared
structure (one repair attempt, then the safe default), and every offer goes out as one card with a fixed layout and
the fixed row: the soft writes it ends in (Draft, Save), Edit, Skip, More. An item in which a person asks the owner for something directly always reaches
him, once.
A real manager on a throwaway store, a recording channel and a stub model. Fictional names only."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import arrive, askcard, cardspec, lookahead, notify, notwanted, ownerroute, settings, todos
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, decision, prompt_body
from tests.suggest_shape import shaped
from tests.test_owner_channel import OWNER_TG, TG, build

KEY = "work-mail-server:m-41"
MAIL = {"key": KEY, "title": "Next prospect batches", "when": "Wed, 16 Dec 2026 16:55:00 -0500",
        "detail": "Dana Reyes <dana@example.org>"}
BODY = ("Could you pull two more batches of prospects for next week, split by sector? "
        "Healthcare first if you can. Thanks.")
NEWS = {"key": "work-mail-server:m-77", "title": "Weekly digest", "when": "Wed, 16 Dec 2026 16:40:00 -0500",
        "detail": "Digest <digest@example.org>"}
WORK = {"rests_on": [f"mail:{KEY}"], "from": "Dana Reyes", "asked": "Two more prospect batches, split by sector.",
        "thing": "request", "kind": "work", "title": "Pull the prospect batches for Dana",
        "would_do": "Dana asked for two more prospect batches split by sector; I will pull them for you to check.",
        "task": "Pull two more batches of prospects split by sector, healthcare first, and send them to me.",
        "why_now": "Dana asked today", "needs": "yes", "deadline": "", "more": "",
        "plan": ["Read Dana Reyes's email about the next prospect batches in your work mailbox",
                 "Pull two batches of 20 prospects each from the CRM, split by sector, healthcare first",
                 "Put them in one sheet and send it to you here; nothing goes to Dana without your yes"],
        # An offer about an email carries its suggested response (gate/replydraft.py).
        "response": {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Re: Next prospect batches",
                     "body": "Hi Dana,\n\nThanks. I will pull the two batches split by sector, healthcare first, "
                             "and send them over.\n\nBest,\nSam"}}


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


def _manager(tmp_path, monkeypatch, *, known=True):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    if known:
        p = m.store.create_person(display="Dana Reyes", note="runs the partner desk at the client firm")
        m.store.add_contact(p["id"], "email", "dana@example.org")
    return m, channel


async def _body(source, item):
    return BODY if item.get("key") == KEY else ""


async def _arrive(m, items, rows, *, model=None, calls=None):
    """Items arriving together, decided by the one decision (stub model answering `rows`)."""
    # The decision, then (when a card about an email has no response that holds) the one direct draft.
    model = model or Model(answer(rows), json.dumps({"response": WORK["response"]}))
    out = await arrive.handle(m, "mail", [dict(i) for i in items], model=model, content=_body)
    if calls is not None:
        calls.extend(model.calls)
    return {"outcome": "sent" if out["cards"] else "quiet", "sent": out["cards"], "outcomes": out["outcomes"]}


def _asks(offer=WORK, **kw):
    return [decision(KEY, "card", offer=offer, direct=True, todo="owner", **kw)]


def _buttons(meta):
    return [b["text"] for row in meta.get("telegram_buttons") or [] for b in row]


def _facts(prompt):
    return [i["facts"] for i in prompt_body(prompt)["items"]]


def _taps(monkeypatch):
    said, edited = [], []

    async def answer_tap(cid, text=""):
        said.append(text)

    async def edit_message(chat_id, message_id, text, buttons=None):
        edited.append((text, buttons))
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    return said, edited


def _tap(rid, choice, msg_id="101"):
    return {"id": f"cb-{rid}-{choice}", "from_id": OWNER_TG, "is_bot": False, "chat_id": OWNER_TG,
            "chat_type": "private", "message_id": msg_id, "text": "", "data": f"ask:{rid}:{choice}"}


def _mute_replies(m):
    assert sg._ensure(m.store)
    for i in range(3):
        sg._write(m.store, "INSERT INTO suggestions(id, pass_slot, text, task, kind, status, created_at) "
                           "VALUES(?,?,?,?,?,?,?)", (9000 + i, "old", f"Draft reply {i}", f"draft {i}", "reply",
                                                     "dismissed", __import__("time").time() - 3600))
    assert "reply" in sg.avoided_kinds(m.store) and "work" not in sg.avoided_kinds(m.store)


def _one_card(channel):
    cards = [c for c in channel.sent if c[3].get("ask_request_id")]
    assert len(cards) == 1, [telegram.visible(c[1]) for c in channel.sent]
    return cards[0]


# --- Part 1 and 3: the facts in, one card out ------------------------------------------------------

@pytest.mark.asyncio
async def test_a_direct_ask_for_work_reaches_the_step_as_facts_and_comes_out_as_one_fixed_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    calls = []
    out = await _arrive(m, [MAIL], _asks(), calls=calls)
    assert out["outcome"] == "sent", out
    assert len(calls) == 1
    facts = _facts(calls[0][1])
    assert len(facts) == 1
    f = facts[0]
    assert f["from"] == "Dana Reyes" and f["who_they_are"] == "runs the partner desk at the client firm"
    assert "two more batches of prospects" in f["says"] and f["asks_owner_directly"] is True
    assert f["subject"] == "Next prospect batches" and f["when"]
    target, text, mode, meta = _one_card(channel)
    assert (target, mode) == (TG, "telegram")
    lines = [ln for ln in telegram.visible(text).split("\n") if ln.strip()]
    assert lines[0] == "Suggested task: " + WORK["title"]
    assert lines[1].startswith("↩ Dana Reyes · email")
    # A card about an email (gate/cardspec.py): the original under its heading (no mailbox is reachable here, so its
    # opening as the decision read it, From who wrote it), the plan under its heading, the response labelled and laid
    # out as an email, then one line saying the rest of the original could not be shown. No file, no paperclip line.
    assert lines[2] == "Original email" and lines[3].startswith("From: Dana Reyes")
    at = lines.index("I would reply")
    assert "two more batches of prospects" in " ".join(lines[3:at])
    assert "What I would do" not in lines            # the plan stays in the record, not on the card at rest
    assert lines[at:at + 5] == ["I would reply", "To: Dana Reyes <dana@example.org>",
                                "Subject: Re: Next prospect batches", "Message:", "Hi Dana,"]
    assert lines[-1] == "Could not be shown: the rest of it (it could not be read)"
    # Work for him ends in a saved file: its action is the soft write Save, then Edit, Skip; nothing is folded.
    assert _buttons(meta) == ["Save", "Edit", "Skip"] and not meta.get("card_more")
    assert askcard.card_problems(text, meta["telegram_buttons"]) == []
    assert cardspec.validate("email offer", text, meta["telegram_buttons"], []) == []


@pytest.mark.asyncio
async def test_a_muted_reply_kind_does_not_mute_a_direct_ask(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_replies(m)
    as_reply = {**WORK, "kind": "reply", "title": "Draft the reply to Dana"}
    out = await _arrive(m, [MAIL], _asks(as_reply))
    assert out["outcome"] == "sent"
    assert _buttons(_one_card(channel)[3]) == ["Draft", "Edit", "Skip"]


@pytest.mark.asyncio
async def test_a_not_wanted_family_does_not_hold_back_a_direct_ask(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    notwanted.mark(m.store, source="mail", item={**MAIL, "key": "work-mail-server:m-1"}, origin="suggestion dismissed")
    assert notwanted.holds(m.store, "mail", dict(MAIL)) is not None          # its family is marked
    out = await _arrive(m, [MAIL], _asks())
    assert out["outcome"] == "sent"
    _one_card(channel)


@pytest.mark.asyncio
async def test_nothing_offered_for_a_direct_ask_is_the_plain_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    # A direct ask the decision left without a card (here even called nothing) is still one card: the plain one.
    out = await _arrive(m, [MAIL], [decision(KEY, "nothing", direct=True, kind="reply",
                                             task="Reply to Dana about the prospect batches")])
    assert out["outcome"] == "sent"
    _, text, _, meta = _one_card(channel)
    shown = telegram.visible(text)
    assert shown.split("\n")[0] == "Suggested task: Reply to Dana Reyes about Next prospect batches"
    assert "1. Read the email from Dana Reyes" not in shown           # the steps: in the record, not at rest
    assert "2. Draft the reply to Dana Reyes about the prospect batches" not in shown
    assert _buttons(meta) == ["Draft", "Edit", "Skip"]
    row = sg.get(m.store, out["sent"][0])
    assert row["kind"] == "reply" and "prospect batches" in row["task"]


@pytest.mark.asyncio
async def test_a_direct_ask_by_email_with_no_reading_is_offered_as_a_drafted_reply(tmp_path, monkeypatch):
    # The owner, 2026-12-17: a card about an email names its sender and subject and offers the soft write its reply
    # ends in (Draft), never a header like "Answer <subject> about their" with no action at all.
    m, channel = _manager(tmp_path, monkeypatch)
    out = await _arrive(m, [MAIL], [decision(KEY, "nothing", direct=True)])
    assert out["outcome"] == "sent"
    _, text, _, meta = _one_card(channel)
    assert _buttons(meta) == ["Draft", "Edit", "Skip"]
    assert telegram.visible(text).split("\n")[0] == "Suggested task: Reply to Dana Reyes about Next prospect batches"


def test_a_direct_ask_that_is_not_an_email_with_no_step_to_take_has_no_action():
    e = {"source": "deal_asks", "item": {"key": "deal_asks:a-1"}, "ref": "deal_asks:a-1", "verdict": {},
         "facts": {"source": "deal_asks", "from": "Dana Reyes", "subject": "Sector split", "says": "Which sector first?"}}
    offer = sg.plain_offer(e)
    assert offer["needs"] == "words" and askcard.offer_actions(offer) == []
    assert offer["title"] == "Dana Reyes asked you about Sector split"


@pytest.mark.asyncio
async def test_a_direct_ask_and_its_to_do_are_one_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(todos, "enabled", lambda: True)
    monkeypatch.setattr(todos, "forwarding", lambda: True)
    monkeypatch.setattr(todos, "place", lambda conf, **kw: ("Work", "source"))
    out = await _arrive(m, [MAIL], _asks())
    entry = todos.get(m.store, sg.arrivals(m.store)[0]["todo_id"])
    assert entry and out["sent"][0] in (entry["card_request_id"], entry["request_id"])
    assert await todos.forward(m, entry["id"]) == "own card"
    _one_card(channel)


@pytest.mark.asyncio
async def test_a_to_do_for_a_direct_ask_is_never_screened(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_replies(m)
    monkeypatch.setattr(todos, "enabled", lambda: True)
    monkeypatch.setattr(todos, "forwarding", lambda: True)
    monkeypatch.setattr(todos, "place", lambda conf, **kw: ("Work", "source"))
    await _arrive(m, [MAIL], _asks({**WORK, "kind": "reply", "title": "Draft the reply to Dana"}))
    entry = todos.get(m.store, sg.arrivals(m.store)[0]["todo_id"])
    assert entry and await todos.forward(m, entry["id"]) in ("own card", "already")
    _one_card(channel)


# --- the buttons -------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_an_offer_about_an_email_shows_everything_at_rest_with_no_more(tmp_path, monkeypatch):
    # A card about an email folds nothing (gate/cardspec.py): the reply and the plan are on it, More opens nothing.
    m, channel = _manager(tmp_path, monkeypatch)
    out = await _arrive(m, [MAIL], _asks())
    _, text, _, meta = _one_card(channel)
    assert [b["text"] for row in meta["telegram_buttons"] for b in row] == ["Save", "Edit", "Skip"]
    assert "I would reply" in telegram.visible(text) and out["sent"]


@pytest.mark.asyncio
async def test_edit_changes_the_task_before_yes_runs_it(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    ran = []

    async def fake_execute(req, notify=True, **kw):
        ran.append(req.prompt)
        return ""
    m.execute = fake_execute
    out = await _arrive(m, [MAIL], _asks())
    sid = out["sent"][0]
    res = await askcard.tap(m, _tap(sid, "edit"))
    assert res["result"] == "editing" and edited == []          # the card is left exactly as it is
    asked = [c for c in channel.sent if c[3].get("card_edit_question") == sid]
    assert len(asked) == 1 and asked[0][1] == "Changes?" and asked[0][3]["telegram_reply_to"] == "101"
    req = m.store.get_request(sid)
    assert req.state == sg.SUGGESTED and req.status.get("card_edit_at")
    from inkbox_claude.gate import cardedit
    assert [r.id for r in cardedit.waiting(m.store)] == [sid]
    await m.take_card_edit(None, req, "only healthcare, and cap it at 40 names")
    assert "only healthcare, and cap it at 40 names" in sg.get(m.store, sid)["task"]
    cards = [c for c in channel.sent if c[3].get("ask_request_id") == sid]
    assert len(cards) == 2 and "only healthcare" in telegram.visible(cards[-1][1])
    # The card he tapped Edit on now says it was replaced, true because the new card went out.
    assert edited and edited[-1][0].rstrip().endswith("Replaced by the newer card below.")
    assert not m.store.get_request(sid).status.get("card_edit_at")
    res = await askcard.tap(m, _tap(sid, "yes", msg_id=str(100 + channel.sent.index(cards[-1]) + 1)))
    await asyncio.sleep(0)
    assert res["result"] == "approved", res
    assert ran and "only healthcare, and cap it at 40 names" in ran[0]


# --- Part 2: the declared structure ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_an_answer_that_breaks_the_schema_gets_one_repair_then_nothing(tmp_path, monkeypatch, caplog):
    m, channel = _manager(tmp_path, monkeypatch)
    calls = []
    broken = {**decision(NEWS["key"], "card"), "offer": {**WORK, "rests_on": NEWS["key"]}, "surprise": "x"}
    caplog.set_level(logging.INFO)
    out = await _arrive(m, [NEWS], [], model=Model(json.dumps({"items": [broken]})), calls=calls)
    assert out["outcome"] == "quiet" and channel.sent == []
    assert len(calls) == 2 and "BROKE THE SCHEMA" in calls[1][1] and "surprise" in calls[1][1]
    assert any("safe default" in r.getMessage() for r in caplog.records)
    assert sg.arrivals(m.store)[0]["outcome"] == "nothing"


@pytest.mark.asyncio
async def test_a_repaired_answer_is_used(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    model = Model(answer([decision(KEY, "card", offer=WORK)]).replace('"kind": "work"', '"kind": "chores"'),
                  answer(_asks()))
    out = await _arrive(m, [MAIL], [], model=model)
    assert out["outcome"] == "sent" and len(model.calls) == 2


def test_the_schema_refuses_unknown_fields_wrong_types_and_values():
    assert sg.validate({"suggestions": [WORK], "quiet_reason": ""}) == []
    assert sg.validate({"suggestions": [{**WORK, "extra": 1}], "quiet_reason": ""})
    assert sg.validate({"suggestions": [{**WORK, "needs": "maybe"}], "quiet_reason": ""})
    assert sg.validate({"suggestions": [{**WORK, "rests_on": [1]}], "quiet_reason": ""})
    assert sg.validate({"suggestions": [{k: v for k, v in WORK.items() if k != "asked"}], "quiet_reason": ""})
    assert sg.validate({"suggestions": [], "quiet_reason": "", "notes": ""})
    assert "SCHEMA:" in sg.SYSTEM and '"would_do"' in sg.SYSTEM


# --- Part 5: nothing else gets noisier ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_non_direct_item_with_a_muted_kind_stays_silent(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_replies(m)
    reply = {**shaped({"kind": "reply", "title": "Draft a reply to the digest", "text": "I can draft a reply.",
                       "task": "Draft a reply to the digest and show it to me.", "why": "the digest"}),
             "rests_on": [f"mail:{NEWS['key']}"]}
    out = await _arrive(m, [NEWS], [decision(NEWS["key"], "card", offer=reply)])
    assert out["outcome"] == "quiet" and channel.sent == []


@pytest.mark.asyncio
async def test_the_per_burst_cap_and_once_per_item_still_hold(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    items = [{**NEWS, "key": f"work-mail-server:n-{i}", "title": f"Topic {i}"} for i in range(5)]
    offers = [shaped({"kind": "info", "title": f"Summarize topic {i} for you", "text": f"Topic {i} {'x' * i} "
                      f"{['alpha', 'beta', 'gamma', 'delta', 'epsilon'][i]} came in; I will summarize it.",
                      "task": f"Summarize topic {i} and send it to me.", "why": "it came in",
                      "refs": [f"mail:work-mail-server:n-{i}"]}) for i in range(5)]
    rows = [decision(it["key"], "card", offer=o) for it, o in zip(items, offers)]
    out = await _arrive(m, items, rows)
    assert out["outcome"] == "sent" and len(out["sent"]) == sg.MAX_PER_EVENT
    model = Model(answer(rows))
    again = await _arrive(m, items, rows, model=model)
    assert again["outcome"] == "quiet" and model.calls == []          # every item was decided before
    # Offers about emails each go out on a card of their own, with the response in its body.
    assert len([c for c in channel.sent if c[3].get("ask_request_id")]) == sg.MAX_PER_EVENT


@pytest.mark.asyncio
async def test_a_group_chat_never_receives_a_suggestion(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    post = {**WORK, "title": "Post the batches in the group chat",
            "would_do": "I will post the batches in the group chat.", "task": "Post the batches in the group chat."}
    out = await _arrive(m, [MAIL], _asks(post))
    assert out["outcome"] == "sent"                       # the direct ask still arrives, as the plain card
    assert {t for t, _, _, _ in channel.sent} == {TG}
    assert "group chat" not in telegram.visible(_one_card(channel)[1])


@pytest.mark.asyncio
async def test_several_offers_on_one_card_keep_one_yes_each(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    second = {**WORK, "kind": "prep", "thing": "event", "title": "Prep the sector review with Dana",
              "would_do": "Your sector review with Dana is tomorrow; I will pull a one-page prep.",
              "task": "Make me a one-page prep for the sector review with Dana and send it to me."}
    review = {"key": "work-mail-server:m-42", "title": "Sector review tomorrow", "detail": "Dana Reyes <dana@example.org>"}
    out = await _arrive(m, [MAIL, review], _asks() + [decision(review["key"], "card", offer={
        **second, "rests_on": [review["key"]]})])
    assert out["outcome"] == "sent" and len(out["sent"]) == 2
    # Two offers about emails: each on a card of its own (its response in the body), each with its own soft write.
    cards = [c for c in channel.sent if c[3].get("ask_request_id")]
    assert len(cards) == 2
    assert [_buttons(c[3])[0] for c in cards] == ["Save", "Save"]
    # Each a card about an email (gate/cardspec.py): nothing folded behind More, each labelled.
    assert all("card_more" not in c[3] and "I would reply" in telegram.visible(c[1]) for c in cards)
