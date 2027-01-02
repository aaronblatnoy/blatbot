"""What an arriving message asks for becomes that work, never a reply about it (gate/asks.py).

The owner, 2026-12-24: "the suggested task should've been to take an actual action, not just reply. if there is a
workproduct to be done this should be happening", "it should do that or at the very least ask for the hard write that
would allow it to finish it", "this stuff needs to be enforceable".

The whole path with canned decisions and canned runs: the decision (gate/arrive.py), the ordinary prepared request and
its run (gate/prepare.py), the hook that holds a write (gate/permhook.py), the approval card, and the owner's own chat.
Made-up people and words only; nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import arrive, asks, prepare, readycard, settings, workers
from inkbox_claude.gate import suggestions as sg
from tests.arrive_shape import Model, answer, ask, decision
from tests.test_arrive import KEY, MAIL, WORK, _body, _cards, _manager, _recorded, _world  # noqa: F401
from tests.test_prepare import check

TG_SEND = "mcp__host__telegram_send"
CHAT = "5550001"
SHARE = "Share the roadmap document from its menu so Dana's system can read it"
SEND_KEY = "Send Dana Reyes the weather API key"
BURST = [{"key": f"{CHAT}:{n}", "title": f"Dana Reyes: {text}", "detail": "Dana Reyes", "when": "2026-12-24T19:0%d:00-05:00" % n}
         for n, text in enumerate(["blatbot remind Robin to share the roadmap document from the menu so my system can read it",
                                   "Thank you", "Robin also send me the weather api key", "Robbo"], start=1)]
ITEM_KEY = f"{CHAT}:1-4"
REPLY_OFFER = {"kind": "reply", "title": "Reply to Dana Reyes", "text": "Dana asked for two things; I would draft the reply.",
               "task": "Draft a reply to Dana about the document and the key.", "why": "Dana asked today"}


@pytest.fixture(autouse=True)
def _first(_world, monkeypatch):
    monkeypatch.delenv("ARRIVE_WORK_FIRST", raising=False)
    monkeypatch.setenv("PREPARE_CHECK", "1")

    async def completes(system, prompt):
        return json.dumps({"completes": True, "why": "it does the task"})
    monkeypatch.setattr(prepare, "ask_model", completes)
    settings.invalidate()


def runs(m, monkeypatch, *calls):
    """Each started run makes the canned call of its turn, held by the real hook, and ends."""
    seen = []

    async def execute(req, **kw):
        seen.append(req)
        m.store.set_state(req.id, "running")
        call = calls[min(len(seen), len(calls)) - 1] if calls else None
        if call:
            assert check(m, m.store.get_request(req.id), *call)[0] == "deny"
        if call is not None:
            await prepare.finish(m, m.store.get_request(req.id), {"ok": True})
    monkeypatch.setattr(m, "execute", execute)
    return seen


def go(m, items, *decisions, source="telegram", **kw):
    model = Model(answer(list(decisions)))

    async def run():
        out = await arrive.handle(m, source, [dict(i) for i in items], model=model, content=_body,
                                  origin={"kind": "timer", "source": source}, **kw)
        for _ in range(20):
            await asyncio.sleep(0)
        return out
    return asyncio.run(run()), model


def said(channel):
    return [telegram.visible(c[1]) for c in channel.sent]


def buttons(m, rid):
    req = m.store.get_request(rid)
    _shown, markup, _full, _ = readycard.render(req, rid, "telegram", m)
    return [b["text"] for row in markup or [] for b in row]


def two_asks(**kw):
    return decision(ITEM_KEY, "card", offer=REPLY_OFFER, direct=True, todo="owner", kind="reply",
                    task="Reply to Dana about the document and the key",
                    asks=[ask(SHARE, "remind"), ask(SEND_KEY, needs="the weather API key")], **kw)


HELD_KEY = (TG_SEND, {"chat": CHAT, "text": "Here is the weather API key: [the weather API key]"})


# -- the example, whole ------------------------------------------------------------------------------------------

def test_two_asks_are_a_reminder_to_him_and_the_send_for_his_yes_and_no_reply_task(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch, HELD_KEY)
    out, model = go(m, BURST, two_asks())
    assert len(model.calls) == 1 and len(seen) == 1
    texts = said(channel)
    assert not any("Reply to" in t for t in texts), texts
    told, card = texts[-1] if "asked you to" in texts[-1] else texts[0], next(t for t in texts if "Suggested task" in t)
    assert told.startswith("Dana Reyes asked you to share the roadmap document\n\n\u21a9 Dana Reyes")
    assert "To do: Share the roadmap document from its menu so Dana's system can read it" in told
    assert len(texts) == 2 and len(_cards(channel)) == 1            # the reminder asks nothing: it is no card
    assert card.startswith("Suggested task: Send Dana Reyes the weather API key")
    assert "Here is the weather API key: [the weather API key]" in card and "Left blank: the weather API key" in card
    rid = _cards(channel)[0][3]["ask_request_id"]
    assert m.store.get_request(rid).state == "pending"
    recorded = _recorded(m)
    assert sorted(r["outcome"] for r in recorded.values()) == ["prepared", "reminder"]
    assert len(out["outcomes"]) == 2


def test_a_message_with_a_blank_can_only_be_edited_or_skipped_and_a_typed_yes_sends_nothing(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    runs(m, monkeypatch, HELD_KEY)
    go(m, BURST, two_asks())
    rid = _cards(channel)[0][3]["ask_request_id"]
    got = buttons(m, rid)
    assert "Edit" in got and "Skip" in got and not any(b.startswith("Send") for b in got)
    performed = []

    async def perform(req):
        performed.append(req.id)
    monkeypatch.setattr(m, "perform_confirmed", perform)
    res = asyncio.run(m.decide_request(rid, "yes"))
    assert not res["ok"] and res["error"] == "Left blank: the weather API key" and performed == []
    assert m.store.get_request(rid).state == "pending"
    # Once the message is whole, the same card offers the send.
    req = m.store.get_request(rid)
    req.status["confirm"]["args"]["text"] = "Here it is."
    m.store.set_state(rid, "pending", status=req.status)
    assert any(b.startswith("Send") for b in buttons(m, rid))


def test_a_send_rule_never_lets_a_message_with_a_blank_go(tmp_path, monkeypatch):
    from inkbox_claude.gate import alwaysrules
    m, channel = _manager(tmp_path, monkeypatch)
    runs(m, monkeypatch, HELD_KEY)
    go(m, BURST, two_asks())
    req = m.store.get_request(_cards(channel)[0][3]["ask_request_id"])
    looked = []
    monkeypatch.setattr(alwaysrules, "covering_send", lambda *a, **k: looked.append(a) or True)
    assert m._send_rule(req, req.status) is None and looked == []


# -- one task an ask; nothing for thanks; a reply for a question ---------------------------------------------------

def test_two_pieces_of_work_are_two_requests_and_two_cards_never_one_reply(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch, (TG_SEND, {"chat": CHAT, "text": "The vendor list: Acorn, Birch, Cedar."}),
                (TG_SEND, {"chat": CHAT, "text": "The venue is booked for Friday at 6."}))
    go(m, BURST, decision(ITEM_KEY, "card", offer=REPLY_OFFER, direct=True, kind="reply", task="Reply to Dana",
                          asks=[ask("Send Dana Reyes the Q3 vendor list"), ask("Book the venue for Friday at 6", "do")]))
    assert [r.status["prepare"]["task"] for r in seen] == ["Send Dana Reyes the Q3 vendor list",
                                                           "Book the venue for Friday at 6"]
    assert len({r.id for r in seen}) == 2
    heads = [t.splitlines()[0] for t in said(channel)]
    assert heads == ["Suggested task: Send Dana Reyes the Q3 vendor list", "Suggested task: Book the venue for Friday at 6"]
    rows = sg._rows(m.store, "SELECT item_key, kind FROM prepared_actions ORDER BY request_id")
    assert [r["item_key"] for r in rows] == [ITEM_KEY, f"{ITEM_KEY}#ask-2"] and "reply" not in {r["kind"] for r in rows}
    # Each request keeps the real item: its chat and messages.
    assert all(r.status["prepare"]["item"]["key"] == ITEM_KEY for r in seen)


def test_thanks_alone_is_nothing(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [BURST[1]], decision(BURST[1]["key"], "nothing", why="thanks"))
    assert seen == [] and channel.sent == [] and [r["outcome"] for r in _recorded(m).values()] == ["nothing"]


def test_a_question_by_email_is_still_a_reply_task(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [MAIL], decision(KEY, "card", prepare=True, offer=WORK, direct=True, kind="reply",
                           task="Reply to Dana that the call is at 3", asks=[ask("Tell Dana when the call is", "words")]),
       source="mail")
    p = seen[0].status["prepare"]
    assert len(seen) == 1 and p["kind"] == "reply" and p["task"] == "Reply to Dana that the call is at 3"
    assert "ask" not in p and "action" not in p and "This run is for ONE thing" not in seen[0].prompt


def test_a_question_in_a_chat_starts_no_run(tmp_path, monkeypatch):
    # He answers his own chats (2026-12-10): a chat that only needs words is as it was.
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [BURST[0]], decision(BURST[0]["key"], "nothing", asks=[ask("Say when the call is", "words")]))
    assert seen == [] and channel.sent == []


# -- the work is done, then one approval -------------------------------------------------------------------------

def test_a_document_asked_for_is_made_by_the_run_then_one_card_sends_it(tmp_path, monkeypatch):
    from inkbox_claude.gate import workactions
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(workers, "available", lambda: True)
    monkeypatch.setattr(workactions, "agent_available", lambda repo=None: True)
    stages = []

    async def execute(req, **kw):
        fresh = m.store.get_request(req.id)
        stages.append(kw.get("continuation") or "")
        m.store.set_state(req.id, "running")
        if len(stages) == 1:
            assert workactions.START_WORK in workactions.offered_tools(fresh)
            assert check(m, fresh, workactions.START_WORK, {"brief": "Write the one-page plan"})[0] == "allow"
            assert channel.sent == []                       # no card for the work itself
            m.store.set_state(req.id, "running", status={**fresh.status, "prepare": {
                **fresh.status["prepare"], "work": {"id": "w1", "state": "running"}}})
        else:
            assert check(m, m.store.get_request(req.id), TG_SEND, {
                "chat": CHAT, "text": "The one-page plan: https://docs.example.com/plan"})[0] == "deny"
        await prepare.finish(m, m.store.get_request(req.id), {"ok": True})
    monkeypatch.setattr(m, "execute", execute)

    def launch(manager, req):
        async def made():
            st = dict(m.store.get_request(req.id).status)
            st["prepare"]["work"] = {"id": "w1", "state": "done", "ok": True, "files": [], "continued": True}
            m.store.set_state(req.id, "approved", status=st)
            await m.execute(m.store.get_request(req.id), continuation="made")
        manager._made = asyncio.ensure_future(made())
    monkeypatch.setattr(workactions, "launch_prepared", launch)
    go(m, [BURST[2]], decision(BURST[2]["key"], "card", offer=REPLY_OFFER, direct=True, kind="agent",
                               task="Start an agent for the plan", asks=[ask("Send Dana Reyes a one-page plan")]))
    assert stages == ["", "made"]
    assert len(channel.sent) == 1 and len(_cards(channel)) == 1
    assert said(channel)[0].startswith("Suggested task: Send Dana Reyes a one-page plan")
    assert any(b.startswith("Send") for b in buttons(m, _cards(channel)[0][3]["ask_request_id"]))


def test_an_action_that_is_itself_a_hard_write_is_that_approval_directly(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    mail = "mcp__example-google__send_gmail_message"
    seen = runs(m, monkeypatch, (mail, {"to": "sam@example.com", "subject": "Friday", "body": "The hall is ours on Friday."}))
    go(m, [BURST[2]], decision(BURST[2]["key"], "card", offer=REPLY_OFFER, direct=True,
                               asks=[ask("Email Sam Lee that the hall is ours on Friday", "do")]))
    assert len(seen) == 1 and len(channel.sent) == 1
    card = m.store.get_request(_cards(channel)[0][3]["ask_request_id"])
    assert card.id == seen[0].id and card.status["confirm"]["tool"] == mail
    assert any(b.startswith("Send") for b in buttons(m, card.id))
    assert said(channel)[0].startswith("Suggested task: Email Sam Lee that the hall is ours on Friday")


# -- enforced by code ----------------------------------------------------------------------------------------------

def test_the_code_refuses_a_reply_only_reading_when_work_was_asked():
    d = {"ref": "telegram:1", "asks": [ask("Send Dana Reyes the Q3 vendor list")]}
    row = {"key": "1", "verdict": "act", "kind": "reply", "task": "Reply to Dana"}
    got = asks.enforce("telegram", d, dict(row))
    assert got["kind"] == "other" and got["task"] == "Send Dana Reyes the Q3 vendor list" and got["ask"]["type"] == "deliver"
    # Words alone keep the reply; a reply that carries the work is not one of words only.
    assert asks.enforce("telegram", {**d, "asks": [ask("Say when", "words")]}, dict(row)) == row
    beside = {**row, "action": "Book the hall"}
    assert asks.enforce("mail", d, dict(beside)) == beside


@pytest.mark.parametrize("outcome,offer", [("card", REPLY_OFFER), ("nothing", None), ("info", None)])
def test_work_is_done_whatever_the_rest_of_the_decision_says(tmp_path, monkeypatch, outcome, offer):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [BURST[2]], decision(BURST[2]["key"], outcome, offer=offer, kind="reply" if offer else "", work=False,
                               doable=False, asks=[ask("Send Dana Reyes the Q3 vendor list")]))
    assert [r.status["prepare"]["task"] for r in seen] == ["Send Dana Reyes the Q3 vendor list"]
    assert channel.sent == []
    # What goes out if the run cannot do it names the work too, never a reply.
    kept = seen[0].status["prepare"]["arrive"]["offer"]
    assert kept["kind"] == "work" and kept["title"] == "Send Dana Reyes the Q3 vendor list"


def test_the_typed_field_is_required_and_checked():
    good = decision("k", "card", offer=REPLY_OFFER, direct=True)
    assert arrive.validate_item(0, good) == []
    missing = {k: v for k, v in good.items() if k != "asks"}
    assert any("lacks 'asks'" in e for e in arrive.validate_item(0, missing))
    assert any("asks is empty though direct_ask" in e for e in arrive.validate_item(0, {**good, "asks": []}))
    assert any("type must be one of" in e for e in arrive.validate_item(0, {**good, "asks": [ask("Do it", "reply")]}))
    assert any("lacks 'needs'" in e for e in arrive.validate_item(0, {**good, "asks": [{"what": "x", "type": "do"}]}))
    assert '"asks"' in arrive.SYSTEM and "a reply is never a substitute for work" in arrive.SYSTEM


def test_a_run_that_only_asks_leave_to_begin_is_refused_and_goes_again():
    p = {"ask": ask("Send Dana Reyes a one-page plan"), "task": "x", "item": BURST[2]}
    start = {"tool": "mcp__host__start_agent", "args": {"brief": "Write the plan"}}
    got = asyncio.run(prepare.check("telegram", p, start))
    assert got["ok"] is False and "only asks leave" in got["why"]
    # A change in a repository keeps its own approval, and other prepared work is as it was.
    assert asyncio.run(prepare.check("telegram", {**p, "ask": ask("Fix the export", "do", repo=True)}, start))["ok"]
    assert asyncio.run(prepare.check("telegram", {"task": "x", "item": BURST[2]}, start))["ok"]


def test_a_secret_is_his_to_give_whatever_the_model_says():
    got = asks.clean([ask(SEND_KEY)])[0]
    assert got["needs"] == "the weather API key"
    p = {"ask": got, "task": SEND_KEY, "item": BURST[2]}
    looked_up = {"tool": TG_SEND, "args": {"chat": CHAT, "text": "Here you go: made-up-value"}}
    res = asyncio.run(prepare.check("telegram", p, looked_up))
    assert res["ok"] is False and "only the owner has the weather API key" in res["why"]
    assert asyncio.run(prepare.check("telegram", p, {"tool": TG_SEND, "args": HELD_KEY[1]}))["ok"]
    # His own words after Edit give it: the message is then judged like any other.
    assert asyncio.run(prepare.check("telegram", {**p, "change": "it is made-up-value"}, looked_up))["ok"]
    text = asks.prompt_text(got, owner="Robin", chat=CHAT)
    assert "Never look up, open, fetch or print a key" in text and "[the weather API key]" in text


def test_a_task_that_needs_him_there_is_still_left_to_him(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [BURST[2]], decision(BURST[2]["key"], "card", offer=REPLY_OFFER, direct=True,
                               asks=[ask("Join the partner call at 3", "do")]))
    assert seen == [] and channel.sent == []


def test_a_repository_change_keeps_the_agent_and_its_own_approval():
    d = {"key": "1:2", "ref": "telegram:1:2", "item": BURST[2], "facts": {}, "kind": "other", "offer": None, "todo": "none",
         "asks": [ask("Fix the export button", "do", repo=True)]}
    one, = asks.expand("telegram", d)
    assert one["kind"] == "agent" and one["outcome"] == "card"


def test_his_own_systems_items_are_not_split():
    d = {"key": "n1", "ref": "meetings:n1", "item": {"key": "n1"}, "facts": {}, "kind": "other", "offer": None,
         "asks": [ask("Send the notes")]}
    assert asks.expand("meetings", d) == [{**d, "asks": asks.clean(d["asks"])}]


# -- reminders ---------------------------------------------------------------------------------------------------

def test_a_reminder_with_a_time_is_set_as_his_own_reminder_and_never_asks(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    go(m, [BURST[0]], decision(BURST[0]["key"], "card", offer=REPLY_OFFER, direct=True, asks=[ask(SHARE, "remind", at=at)]))
    rows = sg._rows(m.store, "SELECT state, scopes_json FROM schedules")
    assert len(rows) == 1 and rows[0]["state"] == "active" and json.loads(rows[0]["scopes_json"]) == []
    assert seen == [] and _cards(channel) == []


def test_a_reminder_whose_time_cannot_be_set_is_told_now(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)

    async def broken(**kw):
        raise ValueError("no")
    monkeypatch.setattr(m.schedules, "propose", broken)
    at = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    go(m, [BURST[0]], decision(BURST[0]["key"], "nothing", asks=[ask(SHARE, "remind", at=at)]))
    assert len(channel.sent) == 1 and "Dana Reyes asked you to share the roadmap" in said(channel)[0]


# -- email ---------------------------------------------------------------------------------------------------------

def _mail(m, monkeypatch, *rows, **kw):
    seen = runs(m, monkeypatch)
    go(m, [MAIL], decision(KEY, "card", prepare=True, offer=WORK, direct=True, kind="reply", task="Reply to Dana",
                           asks=list(rows), **kw), source="mail")
    return seen


def test_an_email_that_asks_to_be_handed_something_is_that_work_carried_by_its_reply(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    req, = _mail(m, monkeypatch, ask("Send Dana Reyes two more prospect batches"))
    p = req.status["prepare"]
    assert p["kind"] == "reply" and p["task"] == "Send Dana Reyes two more prospect batches" and p["ask"]["type"] == "deliver"
    assert "the reply on this thread carrying it" in req.prompt and "Task: Send Dana Reyes two more" in req.prompt


def test_an_email_that_asks_for_things_done_holds_a_write_for_each_beside_the_reply(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    monkeypatch.setattr(prepare, "work_capabilities", lambda systems=None: {
        "file_worker": True, "agent": True, "repo_agent": True, "assignment": False, "discussion": False})
    req, = _mail(m, monkeypatch, ask("Change Dana's title on the club site", "do"), ask("Book the hall for Friday", "do"))
    p = req.status["prepare"]
    assert p["action"] == "Change Dana's title on the club site" and prepare.max_holds(p) == 3
    assert "(2) Book the hall for Friday." in req.prompt and "make 3 held calls" in req.prompt


def test_an_email_no_agent_can_work_on_still_does_the_work_with_its_own_tools(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)                  # the fixture has no agent
    req, = _mail(m, monkeypatch, ask("Change Dana's title on the club site", "do"))
    p = req.status["prepare"]
    assert p["ask"]["what"] == "Change Dana's title on the club site" == p["task"]
    assert "work_not_done" not in p["arrive"]


# -- an ask is never lost ------------------------------------------------------------------------------------------

def test_an_ask_that_waited_for_the_usage_limit_comes_back_alone():
    d = {"key": ITEM_KEY, "ref": f"telegram:{ITEM_KEY}", "item": {"key": ITEM_KEY, "title": "x"}, "facts": {},
         "kind": "", "offer": None, "todo": "none", "open": "",
         "asks": [ask("Send the list"), ask("Book the hall", "do")]}
    first, second = asks.expand("telegram", d)
    assert (first["key"], second["key"]) == (ITEM_KEY, f"{ITEM_KEY}#ask-2")
    back = {**second["item"], "key": second["key"], asks.ONLY: second[asks.PART]}
    one, = asks.expand("telegram", {**d, "key": second["key"], "ref": second["ref"], "item": back})
    assert one["task"] == "Book the hall" and one["key"] == second["key"] and one["item"]["key"] == ITEM_KEY


def test_new_messages_keep_the_run_on_its_ask(tmp_path, monkeypatch):
    m, _ = _manager(tmp_path, monkeypatch)
    seen = runs(m, monkeypatch)
    go(m, [BURST[2]], decision(BURST[2]["key"], "card", direct=True, asks=[ask("Send Dana Reyes the Q3 vendor list")],
                               offer=REPLY_OFFER))
    req = m.store.get_request(seen[0].id)
    m._run_tasks = {}

    async def again():
        prepare._reprepare(m, req, dict(req.status), update="More.")
    asyncio.run(again())
    assert "This run is for ONE thing that was asked" in m.store.get_request(req.id).prompt


# -- a chat answer has a chat's form (gate/channels.py) ------------------------------------------------------------

SHORT = {"to": ["Dana Reyes"], "cc": [], "subject": "", "body": "Yes, at 3."}
QUESTION = {"key": f"{CHAT}:9", "title": "Dana Reyes: is the call at 3?", "detail": "Dana Reyes",
            "when": "2026-12-24T19:15:00-05:00"}


def _chat_offer(**kw):
    return sg.structured({**REPLY_OFFER, "refs": [f"telegram:{CHAT}:9"], "from": "Dana Reyes", "asked": "Is the call at 3?",
                          "plan": ["Read Dana's message on Telegram", "Draft the answer; nothing goes out without your yes"],
                          "from_items": [{"source": "telegram", "item": QUESTION}],
                          "sources": [{"key": f"{CHAT}:9", "source": "telegram", "from": "Dana Reyes",
                                       "when": QUESTION["when"], "says": "is the call at 3?"}], "response": SHORT, **kw})


def test_a_short_chat_answer_from_the_decision_is_kept_and_not_drafted_again(tmp_path, monkeypatch):
    row = decision(QUESTION["key"], "card", offer=REPLY_OFFER, direct=True, asks=[ask("Say if the call is at 3", "words")])
    row["offer"]["response"] = dict(SHORT)
    from inkbox_claude.gate import channels
    assert arrive.validate_item(0, row, channel=channels.for_source("telegram")) == []
    assert any("too short" in e for e in arrive.validate_item(0, row, email=True, channel=channels.EMAIL))
    good, errors = arrive.parse_answer(answer([row]), [QUESTION["key"]], (),
                                       {QUESTION["key"]: channels.for_source("telegram")})
    assert errors == [] and good
    m, channel = _manager(tmp_path, monkeypatch)

    async def never(*a, **k):
        raise AssertionError("drafted again")
    monkeypatch.setattr(sg, "draft_for", never)
    sg._ensure(m.store)
    offer = _chat_offer()
    assert offer["response"]["body"] == "Yes, at 3."
    assert len(asyncio.run(sg._deliver(m, "test", [offer]))) == 1
    assert "Yes, at 3." in said(channel)[0]


def test_the_notice_that_a_chat_answer_could_not_be_drafted_has_no_email_lines(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    asyncio.run(sg.not_drafted(m, _chat_offer()))
    text = said(channel)[0]
    assert "is the call at 3?" in text and "Dana Reyes, " in text and "Could not be drafted:" in text
    assert "Original message" in text and "Original email" not in text
    assert not any(line.startswith(("From:", "To:", "Date:", "Subject:", "Cc:")) for line in text.splitlines())


def test_the_run_after_his_yes_is_told_the_response_answers_a_message():
    text = sg.response_prompt(_chat_offer())
    assert "drafted from the message" in text and "email" not in text and "a Telegram chat reply" in text
    from tests.test_ready_card import OFFER
    assert "drafted from the email" in sg.response_prompt({**OFFER, "refs": [f"mail:{KEY}"], "rests_on": [f"mail:{KEY}"]})
