"""Suggestions in one declared structure, received as one card (gate/suggestions.py, askcard.suggestion_card).

The step is given each arriving item as facts (who sent it and who they are to the owner, when, its subject, what
it says, whether it asks him directly, any deadline, the triage's reading), must answer in the declared structure
(one repair attempt, then nothing), and every offer goes out as one card with a fixed layout and the fixed row
Yes, No, Edit, More. An item in which a person asks the owner for something directly always reaches him, once.
A real manager on a throwaway store, a recording channel and a stub model. Fictional names only."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, lookahead, notify, notwanted, ownerroute, settings, todos
from inkbox_claude.gate import suggestions as sg
from tests.suggest_shape import shaped
from tests.test_owner_channel import OWNER_TG, TG, build

KEY = "work-mail-server:m-41"
MAIL = {"key": KEY, "title": "Next prospect batches", "when": "Wed, 16 Dec 2026 16:55:00 -0500",
        "detail": "Dana Reyes <dana@example.org>"}
BODY = ("Could you pull two more batches of prospects for next week, split by sector? "
        "Healthcare first if you can. Thanks.")
DEMOTED = {"key": KEY, "verdict": "tell", "kind": "reply", "task": "Reply to Dana about the prospect batches",
           "action": "Pull two more prospect batches split by sector", "demoted": True}
NEWS = {"key": "work-mail-server:m-77", "title": "Weekly digest", "when": "Wed, 16 Dec 2026 16:40:00 -0500",
        "detail": "Digest <digest@example.org>"}
WORK = {"rests_on": [f"mail:{KEY}"], "from": "Dana Reyes", "asked": "Two more prospect batches, split by sector.",
        "thing": "request", "kind": "work", "title": "Pull the prospect batches for Dana",
        "would_do": "Dana asked for two more prospect batches split by sector; I will pull them for you to check.",
        "task": "Pull two more batches of prospects split by sector, healthcare first, and send them to me.",
        "why_now": "Dana asked today", "needs": "yes", "deadline": "", "more": ""}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    async def none(now):
        return {}
    monkeypatch.setattr(lookahead, "gather", none)
    for name in [spec[0] for spec in notify.TOPICS.values()] + [notify.ALL]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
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


def _model(offers, calls=None, quiet="nothing here"):
    async def call(system, prompt):
        if calls is not None:
            calls.append((system, prompt))
        return json.dumps({"suggestions": offers, "quiet_reason": quiet})
    return call


async def _body(source, item):
    return BODY if item.get("key") == KEY else ""


def _entry(item=MAIL, verdict=DEMOTED, source="mail"):
    return {"source": source, "item": dict(item), "verdict": dict(verdict) if verdict else None}


def _buttons(meta):
    return [b["text"] for row in meta.get("telegram_buttons") or [] for b in row]


def _facts(prompt):
    out = []
    for line in prompt.splitlines():
        if line.startswith("{") and '"asks_owner_directly"' in line:
            out.append(json.loads(line))
    return out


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
    out = await sg.on_items(m, [_entry()], model=_model([WORK], calls), content=_body)
    assert out["outcome"] == "sent", out
    facts = _facts(calls[0][1])
    assert len(facts) == 1
    f = facts[0]
    assert f["from"] == "Dana Reyes" and f["who_they_are"] == "runs the partner desk at the client firm"
    assert "two more batches of prospects" in f["says"] and f["asks_owner_directly"] is True
    assert f["subject"] == "Next prospect batches" and f["when"] and "split by sector" in f["reading"]
    target, text, mode, meta = _one_card(channel)
    assert (target, mode) == (TG, "telegram")
    lines = [ln for ln in telegram.visible(text).split("\n") if ln.strip()]
    assert lines[0] == WORK["title"]
    assert lines[1] == WORK["would_do"]
    assert lines[2].startswith("↩ Dana Reyes · email")
    assert len(lines) == 3
    assert _buttons(meta) == ["Yes", "No", "Edit", "More"]
    assert askcard.card_problems(text, meta["telegram_buttons"]) == []
    opened = telegram.visible(meta["card_more"])
    assert "Healthcare first" in opened and "runs the partner desk" in opened and WORK["task"] in opened


@pytest.mark.asyncio
async def test_a_muted_reply_kind_does_not_mute_a_direct_ask(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_replies(m)
    as_reply = {**WORK, "kind": "reply", "title": "Draft the reply to Dana"}
    out = await sg.on_items(m, [_entry()], model=_model([as_reply]), content=_body)
    assert out["outcome"] == "sent"
    assert _buttons(_one_card(channel)[3]) == ["Yes", "No", "Edit", "More"]


@pytest.mark.asyncio
async def test_a_not_wanted_family_does_not_hold_back_a_direct_ask(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    notwanted.mark(m.store, source="mail", item={**MAIL, "key": "work-mail-server:m-1"}, origin="suggestion dismissed")
    assert notwanted.holds(m.store, "mail", dict(MAIL)) is not None          # its family is marked
    out = await sg.on_items(m, [_entry()], model=_model([WORK]), content=_body)
    assert out["outcome"] == "sent"
    _one_card(channel)


@pytest.mark.asyncio
async def test_nothing_offered_for_a_direct_ask_is_the_plain_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    out = await sg.on_items(m, [_entry()], model=_model([]), content=_body)
    assert out["outcome"] == "sent"
    _, text, _, meta = _one_card(channel)
    shown = telegram.visible(text)
    assert shown.split("\n")[0] == "Pull two more prospect batches split by sector"
    assert "Dana Reyes asked: Could you pull two more batches of prospects" in shown
    assert _buttons(meta) == ["Yes", "No", "Edit", "More"]
    row = sg.get(m.store, out["sent"][0])
    assert row["kind"] == "work" and "split by sector" in row["task"]


@pytest.mark.asyncio
async def test_a_direct_ask_with_no_step_to_take_has_no_yes(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    bare = {**DEMOTED, "action": "", "task": ""}
    out = await sg.on_items(m, [_entry(verdict=bare)], model=_model([]), content=_body)
    assert out["outcome"] == "sent"
    _, text, _, meta = _one_card(channel)
    assert _buttons(meta) == ["No", "Edit", "More"]
    assert telegram.visible(text).split("\n")[0] == "Answer Dana Reyes"


@pytest.mark.asyncio
async def test_a_direct_ask_and_its_to_do_are_one_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(todos, "enabled", lambda: True)
    monkeypatch.setattr(todos, "forwarding", lambda: True)
    monkeypatch.setattr(todos, "place", lambda conf, **kw: ("Work", "source"))
    out = await sg.on_items(m, [_entry()], model=_model([]), content=_body)
    entry = await todos.on_item(m, "mail", dict(MAIL), kind="reply", forward_after=0, direct=True)
    assert entry and entry["card_request_id"] == out["sent"][0]
    assert await todos.forward(m, entry["id"]) == "own card"
    _one_card(channel)


@pytest.mark.asyncio
async def test_a_to_do_for_a_direct_ask_is_never_screened(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    _mute_replies(m)
    monkeypatch.setattr(todos, "enabled", lambda: True)
    monkeypatch.setattr(todos, "forwarding", lambda: True)
    monkeypatch.setattr(todos, "place", lambda conf, **kw: ("Work", "source"))
    entry = await todos.on_item(m, "mail", dict(MAIL), kind="reply", forward_after=0, direct=True)
    assert todos.get(m.store, entry["id"])["forwarded"] == "card"
    _one_card(channel)


# --- the buttons -------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_more_unfolds_the_source_and_hide_folds_it(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    out = await sg.on_items(m, [_entry()], model=_model([WORK]), content=_body)
    sid = out["sent"][0]
    res = await askcard.tap(m, _tap(sid, "more"))
    assert res["result"] == "opened", res
    text, buttons = edited[-1]
    assert "Healthcare first" in telegram.visible(text)
    assert [b["text"] for row in buttons for b in row] == ["Yes", "No", "Edit", "Hide"]
    res = await askcard.tap(m, _tap(sid, "less"))
    assert res["result"] == "folded"
    assert [b["text"] for row in edited[-1][1] for b in row] == ["Yes", "No", "Edit", "More"]


@pytest.mark.asyncio
async def test_edit_changes_the_task_before_yes_runs_it(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    said, edited = _taps(monkeypatch)
    ran = []

    async def fake_execute(req, notify=True, **kw):
        ran.append(req.prompt)
        return ""
    m.execute = fake_execute
    out = await sg.on_items(m, [_entry()], model=_model([WORK]), content=_body)
    sid = out["sent"][0]
    res = await askcard.tap(m, _tap(sid, "edit"))
    assert res["result"] == "editing" and edited[-1][0] == "Changes?"
    req = m.store.get_request(sid)
    assert req.state == sg.SUGGESTED and req.status.get("card_edit_at")
    from inkbox_claude.gate import cardedit
    assert [r.id for r in cardedit.waiting(m.store)] == [sid]
    await m.take_card_edit(None, req, "only healthcare, and cap it at 40 names")
    assert "only healthcare, and cap it at 40 names" in sg.get(m.store, sid)["task"]
    cards = [c for c in channel.sent if c[3].get("ask_request_id") == sid]
    assert len(cards) == 2 and "only healthcare" in telegram.visible(cards[-1][1])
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
    broken = {**WORK, "rests_on": NEWS["key"], "surprise": "x"}            # wrong type, unknown field
    caplog.set_level(logging.INFO)
    out = await sg.on_items(m, [_entry(NEWS, None)], model=_model([broken], calls), content=_body)
    assert out["outcome"] == "quiet" and channel.sent == []
    assert len(calls) == 2 and "BROKE THE SCHEMA" in calls[1][1] and "surprise" in calls[1][1]
    assert any("broke the schema twice" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_repaired_answer_is_used(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    answers = [json.dumps({"suggestions": [{**WORK, "kind": "chores"}], "quiet_reason": ""}),
               json.dumps({"suggestions": [WORK], "quiet_reason": ""})]

    async def model(system, prompt):
        return answers.pop(0)
    out = await sg.on_items(m, [_entry()], model=model, content=_body)
    assert out["outcome"] == "sent" and answers == []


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
    out = await sg.on_items(m, [_entry(NEWS, {"key": NEWS["key"], "verdict": "tell", "kind": "other", "task": ""})],
                            model=_model([reply]), content=_body)
    assert out["outcome"] == "quiet" and channel.sent == []


@pytest.mark.asyncio
async def test_the_per_burst_cap_and_once_per_item_still_hold(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    items = [{**NEWS, "key": f"work-mail-server:n-{i}", "title": f"Topic {i}"} for i in range(5)]
    offers = [shaped({"kind": "info", "title": f"Summarize topic {i} for you", "text": f"Topic {i} {'x' * i} "
                      f"{['alpha', 'beta', 'gamma', 'delta', 'epsilon'][i]} came in; I will summarize it.",
                      "task": f"Summarize topic {i} and send it to me.", "why": "it came in",
                      "refs": [f"mail:work-mail-server:n-{i}"]}) for i in range(5)]
    out = await sg.on_items(m, [_entry(it, None) for it in items], model=_model(offers), content=_body)
    assert out["outcome"] == "sent" and len(out["sent"]) == sg.MAX_PER_EVENT
    again = await sg.on_items(m, [_entry(it, None) for it in items], model=_model(offers), content=_body)
    assert again["outcome"] == "quiet" and again["note"] == "every item was looked at before"
    assert len([c for c in channel.sent if c[3].get("ask_request_id")]) == 1


@pytest.mark.asyncio
async def test_a_group_chat_never_receives_a_suggestion(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    post = {**WORK, "title": "Post the batches in the group chat",
            "would_do": "I will post the batches in the group chat.", "task": "Post the batches in the group chat."}
    out = await sg.on_items(m, [_entry()], model=_model([post]), content=_body)
    assert out["outcome"] == "sent"                       # the direct ask still arrives, as the plain card
    assert {t for t, _, _, _ in channel.sent} == {TG}
    assert "group chat" not in telegram.visible(_one_card(channel)[1])


@pytest.mark.asyncio
async def test_several_offers_on_one_card_keep_one_yes_each(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    second = {**WORK, "kind": "prep", "thing": "event", "title": "Prep the sector review with Dana",
              "would_do": "Your sector review with Dana is tomorrow; I will pull a one-page prep.",
              "task": "Make me a one-page prep for the sector review with Dana and send it to me."}
    out = await sg.on_items(m, [_entry()], model=_model([WORK, second]), content=_body)
    assert out["outcome"] == "sent" and len(out["sent"]) == 2
    _, text, _, meta = _one_card(channel)
    labels = _buttons(meta)
    assert [x.split(": ")[0] for x in labels[:2]] == ["Yes", "Yes"]
    assert labels[2:] == ["No", "More"]
    assert "Healthcare first" in telegram.visible(meta["card_more"])
