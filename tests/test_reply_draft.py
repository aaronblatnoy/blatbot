"""A suggestion about an email always carries its drafted response (gate/replydraft.py, gate/arrive.py,
gate/readycard.py, gate/suggestions.py, gate/askcard.py).

The owner: "when suggesting an email, i also want the draft attached", "whenever it suggests i respond to an email, i
want the response to already be drafted and attached in the message", and "when suggesting anything to do with an
email, the suggested response HAS to be in the suggestion body. that needs to be enforced via structured output."

The incident these tests rebuild with made-up people and mailboxes: an email from a known sender asked him to confirm a
fact; the one decision said card, prepare true, kind reply; work first was on; yet he got a plain offer with no draft,
and the log said nothing about why. Nothing here sends anything or saves any draft."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (arrive, askcard, emailcard, hosttools, originals, prepare, readycard, replydraft,
                                settings, suggestions as sg)
from inkbox_claude.gate import scopes as scopes_mod
from tests.arrive_shape import Model, answer, decision
from tests.test_arrive import _manager, _recorded, _world  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401

SERVER = "work-mail-server"
KEY = f"{SERVER}:m-90"
REF = f"mail:{KEY}"
SEND = f"mcp__{SERVER}__send_gmail_message"
DRAFT = f"mcp__{SERVER}__draft_gmail_message"
READS = [f"mcp__{SERVER}__search_gmail_messages", f"mcp__{SERVER}__get_gmail_message_content",
         f"mcp__{SERVER}__get_gmail_thread_content"]
MAIL = {"key": KEY, "title": "Did Maya Ortiz lead the harbor survey?", "when": "Thu, 17 Dec 2026 10:05:00 -0500",
        "detail": "Dana Reyes <dana@example.org>", "thread": "thread-harbor-1"}
EMAIL_BODY = ("Hi Sam,\n\nQuick one for our records: did Maya Ortiz lead the harbor survey project last spring? "
              "Could you confirm when you get a chance?\n\nThanks,\nDana")
TASK = ("Check the records on whether Maya Ortiz led the harbor survey, then draft a reply to Dana Reyes "
        "confirming it.")
RESPONSE = {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Re: Did Maya Ortiz lead the harbor survey?",
            "body": "Hi Dana,\n\nYes, Maya Ortiz led the harbor survey project last spring, from scoping to the final "
                    "report.\n\nBest,\nSam"}
OFFER = {"rests_on": [REF], "from": "Dana Reyes", "asked": "Whether Maya Ortiz led the harbor survey.",
         "thing": "request", "kind": "reply", "title": "Reply to Dana Reyes about the harbor survey",
         "would_do": "Dana asked whether Maya led the harbor survey; I will check the records and draft the reply.",
         "plan": ["Read Dana Reyes's email of today in your work mailbox",
                  "Search the shared drive for the harbor survey records",
                  "Draft the reply to Dana; you approve before it sends"],
         "task": TASK, "why_now": "Dana asked today", "needs": "yes", "deadline": "", "more": "", "response": RESPONSE}
RUN_REPLY = {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Re: Did Maya Ortiz lead the harbor survey?",
             "body": "Hi Dana,\n\nYes. Maya Ortiz led the harbor survey from March to June; the project file names her "
                     "as lead on the final report.\n\nBest,\nSam"}


def incident_decision(**over):
    d = decision(KEY, "card", prepare=True, kind="reply", task=TASK, offer=dict(OFFER), todo="owner", direct=True,
                 why="Dana asks him to confirm a fact")
    d.update(over)
    return d


@pytest.fixture(autouse=True)
def _work_first(_world, monkeypatch, tmp_path):
    """Work first at its default (on); the original email as code reads it; the mailbox's scopes reads only."""
    monkeypatch.delenv("ARRIVE_WORK_FIRST", raising=False)
    monkeypatch.delenv("PREPARE_REPLIES_PER_HOUR", raising=False)
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    monkeypatch.setenv("BLATBOT_ORIGINALS_DIR", str(tmp_path / "originals"))

    async def read(source, item, **kw):
        msg = originals.email_of({"from": "Dana Reyes <dana@example.org>", "to": "Sam Lee <sam@example.org>",
                                  "date": "Thu, 17 Dec 2026 10:05:00 -0500", "subject": MAIL["title"],
                                  "body": EMAIL_BODY})
        return originals.email_original(msg, [], title=MAIL["title"], when=MAIL["when"])
    monkeypatch.setattr(originals, "read", read)
    mailbox(monkeypatch, READS)
    settings.invalidate()


def mailbox(monkeypatch, tools):
    """The item's mailbox with exactly these tools in the scopes a prepared run is given."""
    monkeypatch.setitem(scopes_mod.SCOPES, "test_work_mail", {"tools": list(tools)})
    monkeypatch.setattr(prepare, "scopes_for", lambda source, item: ["test_work_mail"])


def run(m, model, items=(MAIL,)):
    return asyncio.run(arrive.handle(m, "mail", [dict(i) for i in items], model=model,
                                     content=lambda *a: _body(), origin={"kind": "timer", "timer_id": 7}))


async def _body():
    return EMAIL_BODY


def prepared_request(m):
    rows = sg._rows(m.store, "SELECT request_id FROM prepared_actions")
    assert len(rows) == 1
    return m.store.get_request(rows[0]["request_id"])


def sent_cards(channel):
    return [c for c in channel.sent if c[3].get("ask_request_id")]


def labels(card):
    return [b["text"] for row in card[3].get("telegram_buttons") or [] for b in row]


def nothing_left(m):
    """Nothing was sent to anyone and no draft was saved: every message went to him, no write was performed."""
    caller = getattr(m, "caller", None)
    perform = getattr(caller, "perform", None)
    assert perform is None or not getattr(perform, "await_count", 0)


# ---------------------------------------------------------------------------------------------
# the incident, as a regression
# ---------------------------------------------------------------------------------------------

def test_the_incident_a_reads_only_mailbox_still_gives_one_card_with_the_draft(tmp_path, monkeypatch, caplog):
    m, channel = _manager(tmp_path, monkeypatch)
    caplog.set_level(logging.INFO)
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    m.execute.assert_awaited_once()                      # worked first: the run reads the records
    assert channel.sent == []                            # and nothing is sent while it works
    assert "allows no draft or send from here" in req.prompt and "suggested_response" in req.prompt
    assert req.status["prepare"]["item"][replydraft.ITEM_KEY] == RESPONSE    # stored before the run
    # The cause, as it was: that mailbox's scopes carry no send and no draft tool, so a held reply is refused.
    m.store.set_state(req.id, "running")
    verdict, why, _ = check(m, req, SEND, {"to": "dana@example.org", "body": "x"}, allowed=set(READS))
    assert verdict == "deny" and "outside this prepared task's scope" in why
    # The run delivers its reply instead (deliver_result with reply), then ends.
    got, problems = hosttools.result_inputs({"header": "Reply to Dana Reyes about the harbor survey is ready",
                                             "source": "Dana Reyes · email · 10:05 AM",
                                             "plan": ["Read Dana Reyes's email of today in your work mailbox",
                                                      "Checked the harbor survey project file on the shared drive",
                                                      "Wrote the reply below confirming Maya led it"],
                                             "result": RUN_REPLY["body"], "reply": RUN_REPLY}, req)
    assert problems == [] and m.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    sent = sent_cards(channel)
    assert len(sent) == 1                                 # one card
    text = telegram.visible(sent[0][1])
    order = [text.index(x) for x in ("Suggested task: Reply to Dana Reyes about the harbor survey",
                                      "↩ Dana Reyes · email · 10:05 AM",
                                      "Original email\nFrom: Dana Reyes <dana@example.org>",   # labelled, as an email
                                      "Quick one for our records",
                                      "I would reply\n",                                       # labelled, as an email
                                      "To: Dana Reyes <dana@example.org>",
                                      "Subject: Re: Did Maya Ortiz lead",
                                      "the project file names her",
                                      "Note: This mailbox allows no draft or send from here")]
    assert order == sorted(order) and "📎" not in text and "What I did" not in text   # the steps: in the record
    assert labels(sent[0]) == ["Edit", "Skip"]            # no Send, no Draft: neither can be carried out there
    assert not sent[0][3].get("generated_files")          # no text file goes with the card (2026-12-18)
    fresh = m.store.get_request(req.id)
    assert fresh.state == "pending" and "confirm" not in fresh.status       # nothing a tap could send
    assert fresh.status["prepare"]["item"][replydraft.ITEM_KEY] == RUN_REPLY    # the run's reply replaced it
    assert asyncio.run(m.decide_request(req.id, "yes", actor="Sam"))["ok"] is False   # a yes carries out nothing
    assert any(f"[arrive] {REF}: prepared first, with no held write: This mailbox allows no draft or send"
               in r.getMessage() for r in caplog.records)
    assert len(telegram.visible(sent[0][1])) <= askcard.CARD_ROOM
    nothing_left(m)


def test_the_same_decision_on_a_mailbox_that_can_draft_and_send_holds_the_send(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    assert "allows no" not in req.prompt
    m.store.set_state(req.id, "running")
    assert m.store.note_prepared_why(req.id, "Dana asked today.", ready={
        "header": "Reply to Dana Reyes about the harbor survey is ready", "source": "Dana Reyes · email · 10:05 AM",
        "plan": ["Read Dana Reyes's email of today in your work mailbox",
                 "Checked the harbor survey project file on the shared drive", "Wrote the reply below"],
        "options": ["send", "draft"]})
    args = {"user_google_email": "sam@example.org", "to": "dana@example.org", "thread_id": "thread-harbor-1",
            "subject": RUN_REPLY["subject"], "body": RUN_REPLY["body"]}
    assert check(m, req, SEND, args, allowed=set(READS + [SEND, DRAFT]))[0] == "deny"     # held, not sent
    monkeypatch.setattr(prepare, "check", lambda *a, **k: _ok())
    monkeypatch.setattr(askcard, "offers_draft", lambda req: True)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    sent = sent_cards(channel)
    assert len(sent) == 1
    assert labels(sent[0]) == ["Send", "Draft", "Edit", "Skip"]
    text = telegram.visible(sent[0][1])
    assert text.index("From: Dana Reyes") < text.index("I would reply\n") < text.index("To: Dana Reyes")
    assert "allows no" not in text
    assert m.store.get_request(req.id).status["prepare"]["item"][replydraft.ITEM_KEY]["body"] == RUN_REPLY["body"]
    nothing_left(m)


async def _ok():
    return {"ok": True, "why": "it answers"}


# ---------------------------------------------------------------------------------------------
# the hourly limits
# ---------------------------------------------------------------------------------------------

def test_over_the_general_hourly_limit_a_reply_is_still_prepared(tmp_path, monkeypatch):
    monkeypatch.setenv("PREPARE_PER_HOUR", "0")
    settings.invalidate()
    m, channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision()])))
    m.execute.assert_awaited_once()
    assert _recorded(m)[REF]["outcome"] == "prepared"
    spec = next(k for k in settings.KNOBS if k["name"] == "PREPARE_REPLIES_PER_HOUR")
    assert spec["default"] == 30 and spec["kind"] == "number"


def test_over_the_reply_limit_the_card_carries_the_draft_made_from_the_email_alone(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("PREPARE_REPLIES_PER_HOUR", "0")
    settings.invalidate()
    caplog.set_level(logging.INFO)
    m, channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision()])))
    m.execute.assert_not_called()                         # no run past the replies' budget
    sent = sent_cards(channel)
    assert len(sent) == 1
    text = telegram.visible(sent[0][1])
    assert RESPONSE["body"].split("\n\n")[1] in text and "The records were not checked" in text
    assert labels(sent[0]) == ["Edit", "Skip"]
    rec = _recorded(m)[REF]
    assert rec["outcome"] == "card" and "PREPARE_REPLIES_PER_HOUR" in rec["decision"]["not_prepared_first"]
    assert any(f"[arrive] {REF}: not prepared first: the hourly limit on prepared replies" in r.getMessage()
               for r in caplog.records)
    nothing_left(m)


def test_a_non_reply_over_the_general_limit_is_logged_with_its_reason(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("PREPARE_PER_HOUR", "0")
    settings.invalidate()
    caplog.set_level(logging.INFO)
    m, channel = _manager(tmp_path, monkeypatch)
    item = {"key": "tg-team:-1001:77", "title": "Rosa Vance: fix the export on the tracker please"}
    run(m, Model(answer([decision(item["key"], "card", prepare=True, kind="email", task="Email the team the fix",
                                  offer={"kind": "work", "title": "Email the team about the export fix",
                                         "text": "I will email the team.", "task": "Email the team the fix",
                                         "refs": [f"telegram:{item['key']}"], "response": None},
                                  direct=True, work=True, doable=True)])), items=[item])
    assert any("not prepared first:" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------------------------
# needs his words; a failed run; both failing
# ---------------------------------------------------------------------------------------------

BLANK_RESPONSE = {**RESPONSE, "body": "Hi Dana,\n\nHappy to help with the harbor survey records. I can have them to you "
                                      "by [the date you can send the records].\n\nBest,\nSam"}


def test_needs_his_words_is_drafted_with_one_blank_and_the_card_names_it(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision(offer={**OFFER, "needs": "words", "response": BLANK_RESPONSE},
                                           prepare=False)])))
    req = prepared_request(m)
    m.execute.assert_awaited_once()                       # a reply is worked first even when it needs his words
    assert "ONE blank in square brackets" in req.prompt
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": False, "error": "timed out"}))
    text = telegram.visible(sent_cards(channel)[0][1])
    assert "[the date you can send the records]" in text
    assert "Left blank: the date you can send the records" in text


@pytest.mark.parametrize("ending", [{"ok": False, "error": "timed out"}, {"ok": True}])
def test_a_failed_or_empty_preparation_gives_the_draft_with_the_records_not_checked(tmp_path, monkeypatch, ending):
    m, channel = _manager(tmp_path, monkeypatch)
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), ending))
    sent = sent_cards(channel)
    assert len(sent) == 1
    text = telegram.visible(sent[0][1])
    assert "Maya Ortiz led the harbor survey project last spring" in text
    assert "The records were not checked: drafted from the email alone" in text
    assert "allows no" not in text and labels(sent[0]) == ["Edit", "Skip"]
    assert "timed out" not in text
    nothing_left(m)


def test_an_email_answer_without_a_response_is_asked_once_more_then_drafted_directly(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    settings.invalidate()
    bare = answer([incident_decision(offer={**OFFER, "response": None}, prepare=False)])
    direct = json.dumps({"response": RESPONSE})
    model = Model(bare, bare, direct)
    run(m, model)
    assert len(model.calls) == 3                          # the answer, the one repair, the one direct draft
    assert "lacks 'response'" in model.calls[1][1]
    assert "no tools and no records" in model.calls[2][0]
    text = telegram.visible(sent_cards(channel)[0][1])
    assert "To: Dana Reyes" in text and "Maya Ortiz led the harbor survey project last spring" in text


def test_both_drafts_failing_gives_a_notice_and_never_a_draftless_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    bare = answer([incident_decision(offer={**OFFER, "response": None})])
    model = Model(bare, bare, "not a response")
    run(m, model)
    assert sent_cards(channel) == []                           # no email card without its response
    assert len(channel.sent) == 1
    assert "could not be drafted" in telegram.visible(channel.sent[0][1])
    m.execute.assert_not_called()
    assert _recorded(m)[REF]["outcome"] == "failed"


# ---------------------------------------------------------------------------------------------
# work an agent cannot do; a card that is not a reply
# ---------------------------------------------------------------------------------------------

def test_an_email_asking_for_work_no_agent_can_do_gets_its_reply(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    resp = {**RESPONSE, "body": "Hi Dana,\n\nThanks for sending this over. I will look into the harbor dashboard and "
                                "come back to you this week.\n\nBest,\nSam"}
    run(m, Model(answer([incident_decision(action="Build the harbor dashboard in the survey repo", action_repo=True,
                                           offer={**OFFER, "response": resp})])))
    req = prepared_request(m)
    item = req.status["prepare"]["item"]
    assert item[replydraft.WORK_KEY] == "no agent here can do it"
    assert "The work this email asks for is not done here" in req.prompt
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    text = telegram.visible(sent_cards(channel)[0][1])
    assert "I will look into the harbor dashboard" in text
    assert "not prepared" not in text                                  # the card is the reply; why is on the request


def test_a_card_that_is_not_about_an_email_is_unchanged(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    item = {"key": "ci:acme/tracker:991:1", "title": "Checks failed on main"}
    offer = {"kind": "fix", "title": "Fix the failing checks on the tracker", "text": "I will look at the failure.",
             "task": "Find why the checks failed and fix them.", "refs": [f"code:{item['key']}"], "response": None}
    run(m, Model(answer([decision(item["key"], "card", prepare=True, kind="fix", task="Fix the checks",
                                  offer=offer, direct=True)])), items=[item])
    for c in sent_cards(channel):
        text = telegram.visible(c[1])
        assert "Draft reply" not in text and "To:" not in text
    assert sg.validate({"suggestions": [sg_offer(offer)], "quiet_reason": ""}) == []   # no response needed
    nothing_left(m)


def sg_offer(idea):
    from tests.suggest_shape import shaped
    return shaped(idea)


# ---------------------------------------------------------------------------------------------
# the structure and its check
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body,broken", [
    (RESPONSE["body"], ""),
    ("Hi Dana, TODO confirm the dates and the rest of the details here.", "placeholder"),
    ("Hi Dana, I can do <insert date> for the review if that works for you.", "placeholder"),
    ("Hi Dana, lorem ipsum dolor sit amet, consectetur adipiscing elit sed do.", "placeholder"),
    ("Yes.", "too short"),
    ("I would reply that Maya led the harbor survey and thank her for asking.", "describes the reply"),
    ("Hi Dana, it is [the date] at [the place] with [the people] next week.", "blanks"),
    ("Hi Dana, I can send them over by [the date you can send them] this week.", ""),
])
def test_the_response_check(body, broken):
    errs = replydraft.problems({**RESPONSE, "body": body})
    assert (not errs) if not broken else any(broken in e for e in errs)
    assert replydraft.problems({**RESPONSE, "to": []})


def test_the_schema_and_the_validation_require_the_response_on_email_items_only():
    assert "response" in arrive.SYSTEM and "REQUIRED when the offer rests on an email" in arrive.SYSTEM
    assert "response" in sg.SYSTEM
    row = incident_decision(offer={**OFFER, "response": None})
    good, errors = arrive.parse_answer(json.dumps({"items": [row]}), [KEY], {KEY})
    assert good == {} and any("lacks 'response'" in e for e in errors)
    good, errors = arrive.parse_answer(json.dumps({"items": [row]}), [KEY], set())
    assert errors == [] and KEY in good                                # not an email: no response needed
    placeholder = incident_decision(offer={**OFFER, "response": {**RESPONSE, "body": "TODO write the reply here please"}})
    assert arrive.parse_answer(json.dumps({"items": [placeholder]}), [KEY], {KEY})[1]


# ---------------------------------------------------------------------------------------------
# the cards: the response in the body, and no email card without one
# ---------------------------------------------------------------------------------------------

def test_the_offer_card_shows_the_response_in_its_body(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    settings.invalidate()
    run(m, Model(answer([incident_decision(prepare=False)])))
    sent = sent_cards(channel)
    assert len(sent) == 1
    text = telegram.visible(sent[0][1])
    assert text.index("Original email\nFrom: Dana Reyes") < text.index("I would reply\n") < \
        text.index("To: Dana Reyes") and "What I would do" not in text
    assert RESPONSE["body"].split("\n\n")[1] in text and "📎" not in text
    req = m.store.get_request(sent[0][3]["ask_request_id"])
    assert req.status[sg.OFFER_KEY]["response"] == RESPONSE                 # stored on the request
    assert "Start from it" in req.prompt                                      # the run after Yes starts from it
    assert len(text) <= askcard.CARD_ROOM


def test_a_long_original_and_the_response_are_both_whole(tmp_path, monkeypatch):
    long_email = "Hi Sam,\n\n" + "\n\n".join(("The harbor survey notes ran long this year. " * 8).strip()
                                               for _ in range(14)) + "\n\nThanks,\nDana"

    async def read(source, item, **kw):
        msg = originals.email_of({"from": "Dana Reyes <dana@example.org>", "to": "Sam Lee <sam@example.org>",
                                  "subject": MAIL["title"], "body": long_email})
        return originals.email_original(msg, [], title=MAIL["title"], when=MAIL["when"])
    monkeypatch.setattr(originals, "read", read)
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    settings.invalidate()
    run(m, Model(answer([incident_decision(prepare=False)])))
    parts = [telegram.visible(c[1]) for c in channel.sent if c[2] == "telegram"]
    text = "\n\n".join(parts)
    assert RESPONSE["body"].split("\n\n")[1] in text and emailcard.CUT_LINE not in text
    assert " ".join(long_email.split()) in " ".join(text.split())      # the original whole, over several messages
    assert len(parts) > 1 and all(telegram._u16(p) <= askcard.CARD_ROOM for p in parts)


def _email_req(status, state="pending", rid=41):
    return SimpleNamespace(id=rid, state=state, summary="Reply to Dana", chat_id="owner", prompt="p", status=status)


def test_no_entry_point_renders_an_email_card_without_a_response(tmp_path, monkeypatch):
    offer = sg.normalize({**OFFER, "response": None})
    offer.update({"sources": [{"source": "mail", "from": "Dana Reyes", "subject": MAIL["title"]}], "attachments": []})
    offer_req = _email_req({"suggestion_id": 41, sg.OFFER_KEY: offer})
    with pytest.raises(replydraft.MissingResponse):
        askcard.suggestion_card(offer, 41, "telegram", req=offer_req)
    with pytest.raises(replydraft.MissingResponse):
        askcard.offer_card("x", 41, "telegram", req=offer_req)
    with pytest.raises(replydraft.MissingResponse):
        askcard.render_card("x", 41, "telegram", req=offer_req)
    with pytest.raises(replydraft.MissingResponse):
        askcard.render_card("x", 41, "imessage", req=offer_req)
    with pytest.raises(replydraft.MissingResponse):
        askcard.offers_card([dict(offer, id=41), dict(offer, id=42)], 41, "telegram", req=offer_req)
    with pytest.raises(ValueError, match="lacks 'response'"):
        sg.structured({**OFFER, "refs": [REF], "response": None})
    # A ready card about an email whose held write is not the email, with no response kept.
    ready_status = {"feed_source": "mail", "confirm": {"tool": "mcp__host__start_agent", "args": {"brief": "x"},
                                                       "prepared": True},
                    "prepare": {"item": dict(MAIL), "task": TASK, "kind": "agent",
                                readycard.MARK: {"ref": REF, "offer": {}}}}
    ready_req = _email_req(ready_status, rid=43)
    for call in (lambda: readycard.card(ready_req), lambda: readycard.text(ready_req),
                 lambda: readycard.render(ready_req, 43, "telegram"),
                 lambda: askcard.render_card("x", 43, "telegram", req=ready_req),
                 lambda: readycard.result_text(ready_req, {"header": "Prep is ready", "source": "Dana · email",
                                                           "plan": ["Read it", "Wrote it"], "result": "x"})):
        with pytest.raises(replydraft.MissingResponse):
            call()
    with pytest.raises(replydraft.MissingResponse):
        asyncio.run(prepare.ask_text(None, ready_req, ready_status["confirm"]))
    # And the sender: an email offer with no response is never delivered; when the direct draft also gives none, he
    # gets the plain notice alone, which is not a card for any request (gate/replynotice.py).
    m, channel = _manager(tmp_path, monkeypatch)
    bare = sg.normalize({**OFFER, "response": None})
    bare.update({"from_items": [{"source": "mail", "item": dict(MAIL)}]})
    assert asyncio.run(sg._deliver(m, "test-slot", [bare])) == []
    assert [c for c in channel.sent if c[3].get("ask_request_id")] == []
    assert len(channel.sent) == 1 and "could not be drafted" in telegram.visible(channel.sent[0][1])


# ---------------------------------------------------------------------------------------------
# a card he already has keeps working: an older email offer gets its response before it is laid out again
# ---------------------------------------------------------------------------------------------

def _old_offer(tmp_path, monkeypatch):
    """An offer about an email as one sent before every email offer carried its response: no response, no draft."""
    from tests.test_owner_channel import OWNER_TG
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "0")
    settings.invalidate()
    run(m, Model(answer([incident_decision(prepare=False)])))
    rid = sent_cards(channel)[0][3]["ask_request_id"]
    req = m.store.get_request(rid)
    offer = dict(req.status[sg.OFFER_KEY])
    offer.pop("response", None)
    offer["attachments"] = [a for a in offer["attachments"] if a.get("kind") != "draft"]
    m.store.put_status(rid, sg.OFFER_KEY, offer)
    assert sg.needs_response(m.store.get_request(rid))
    tapped = []

    async def answer_tap(cid, text=""):
        tapped.append(text)

    async def edit_message(chat_id, message_id, text, buttons=None, **kw):
        tapped.append(text)
    monkeypatch.setattr(telegram, "answer_tap", answer_tap)
    monkeypatch.setattr(telegram, "edit_message", edit_message)
    tap = {"id": f"cb-{rid}-more", "from_id": OWNER_TG, "is_bot": False, "chat_id": OWNER_TG,
           "chat_type": "private", "message_id": "101", "text": "", "data": f"ask:{rid}:more"}
    return m, channel, rid, tap


def test_more_on_an_older_email_offer_writes_its_response_and_the_card_comes_again(tmp_path, monkeypatch):
    m, channel, rid, tap = _old_offer(tmp_path, monkeypatch)

    async def direct(system, prompt):
        assert "no tools and no records" in system and "Quick one for our records" in prompt
        return json.dumps({"response": RESPONSE})
    monkeypatch.setattr(prepare, "ask_model", direct)
    out = asyncio.run(_tap_and_settle(m, tap))
    assert out["result"] == "reissued"
    sent = sent_cards(channel)
    assert len(sent) == 2 and sent[-1][3]["ask_request_id"] == rid          # the card again, on the same ask
    text = telegram.visible(sent[-1][1])
    assert text.index("Original email\nFrom: Dana Reyes") < text.index("I would reply\n") < \
        text.index("To: Dana Reyes") and "What I would do" not in text
    assert RESPONSE["body"].split("\n\n")[1] in text and "📎" not in text
    assert not sent[-1][3].get("generated_files")               # no text file of the draft (2026-12-18)
    stored = m.store.get_request(rid).status[sg.OFFER_KEY]
    assert stored["response"] == RESPONSE and not sg.needs_response(m.store.get_request(rid))
    assert "Start from it" in m.store.get_request(rid).prompt


async def _tap_and_settle(m, tap):
    out = await askcard.tap(m, tap)
    for _ in range(20):
        await asyncio.sleep(0.01)          # the card goes out through the outbox
    return out


def test_an_older_email_offer_whose_direct_draft_fails_gets_the_notice_never_silence(tmp_path, monkeypatch):
    m, channel, rid, tap = _old_offer(tmp_path, monkeypatch)
    before = len(channel.sent)
    out = asyncio.run(askcard.tap(m, tap))                # the model is not there in tests: the call fails
    assert out["result"] == "not drafted"
    new = channel.sent[before:]
    assert len(new) == 1 and not new[0][3].get("ask_request_id")
    assert "Reply to Dana Reyes about Did Maya Ortiz lead the harbor survey? could not be drafted" in \
        telegram.visible(new[0][1])
    # Once: a second tap tries nothing again and sends no second notice.
    asyncio.run(askcard.tap(m, tap))
    assert len(channel.sent) == before + 1


def test_a_resend_or_the_console_of_an_older_email_offer_writes_its_response_first(tmp_path, monkeypatch):
    m, channel, rid, _ = _old_offer(tmp_path, monkeypatch)
    monkeypatch.setattr(prepare, "ask_model", lambda s, p: _json_response())
    view = asyncio.run(askcard.card_view(m, m.store.get_request(rid)))
    assert "error" not in view
    assert m.store.get_request(rid).status[sg.OFFER_KEY]["response"] == RESPONSE
    # And a re-send (a reminder, his Edit's new card) is laid out with it.
    asyncio.run(m.send_to_approver("x", kind="proactive", ask=rid, topic="suggestions", channel="telegram"))
    assert RESPONSE["body"].split("\n\n")[1] in telegram.visible(sent_cards(channel)[-1][1])


async def _json_response():
    return json.dumps({"response": RESPONSE})


# ---------------------------------------------------------------------------------------------
# the Send press covers exactly the email the card shows
# ---------------------------------------------------------------------------------------------

def test_the_send_press_covers_exactly_the_email_the_ready_card_shows(held_reply, monkeypatch, tmp_path):
    from inkbox_claude.gate import sendpress
    from tests import test_ready_card as RC
    scope = tmp_path / "vendor-rating-scope.pdf"
    scope.write_bytes(b"%PDF-1.4 a one-page scope")
    monkeypatch.setitem(RC.HELD, "attachments", [str(scope)])
    m = held_reply
    req, _ = RC.ready_request(m)
    c = req.status["confirm"]
    shown_call, d = readycard.call_of(req, c)
    shown = readycard.draft_email(req, shown_call, d, askcard.email_body(d.get("content")))
    on_card = replydraft.from_message(shown)                               # the email laid out on the card
    held = readycard.card_response(req, c)

    def addresses(people):
        from email.utils import getaddresses
        return sorted(a.lower() for _, a in getaddresses(list(people or [])))
    # The same people (the card names them where it knows them), the same Subject and the same words.
    assert addresses(on_card["to"]) == addresses(held["to"]) and addresses(on_card["cc"]) == addresses(held["cc"])
    assert (on_card["subject"], on_card["body"]) == (held["subject"], held["body"])
    text = telegram.visible(askcard.render_card("", req.id, "telegram", req=req, manager=m)[0])
    assert on_card["body"].split("\n\n")[1] in text
    pid = sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)
    press = sendpress.presses(m.store, req.id)[0]
    assert pid and press["fingerprint"] == sendpress.fingerprint(c["tool"], c["args"])
    pressed_call = json.loads(press["call_json"])
    pressed_args = pressed_call.get("args") if isinstance(pressed_call, dict) and "args" in pressed_call \
        else pressed_call
    pressed_mail = replydraft.from_message(emailcard.from_call(pressed_args))
    assert pressed_mail["body"].strip().startswith(on_card["body"].strip())     # his signature may follow it
    assert addresses(pressed_mail["to"]) == addresses(on_card["to"]) and pressed_mail["subject"] == on_card["subject"]
    assert sendpress.pressed(m.store, req.id, c["tool"], c["args"])
    # Edit changes the response: the new held email is another call, and the earlier press does not match it.
    edited = {**c["args"], "body": "Hi Dana,\n\nShorter now, with the scope attached.\n\nBest,\nSam"}
    assert not sendpress.pressed(m.store, req.id, c["tool"], edited)
    assert sendpress.guard(m, m.store.get_request(req.id), c["tool"], edited, by="test") == sendpress.REFUSED


# ---------------------------------------------------------------------------------------------
# no identifier on an email card, and no text file with it (gate/cardids.py, gate/cardspec.py, 2026-12-18)
# ---------------------------------------------------------------------------------------------

def _email_ready_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    m.store.set_state(req.id, "running")
    got, problems = hosttools.result_inputs({"header": "Reply to Dana Reyes about the harbor survey is ready",
                                             "source": "Dana Reyes · email · 10:05 AM",
                                             "plan": ["Read Dana Reyes's email of today in your work mailbox",
                                                      "Checked the harbor survey project file on the shared drive",
                                                      "Wrote the reply below confirming Maya led it"],
                                             "result": RUN_REPLY["body"], "reply": RUN_REPLY}, req)
    assert problems == [] and m.store.note_prepared_result(req.id, got)
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    sent = sent_cards(channel)
    assert len(sent) == 1
    return m, m.store.get_request(req.id), sent[0]


def test_an_emails_original_and_its_draft_are_on_the_card_and_never_attached(tmp_path, monkeypatch):
    # The owner, 2026-12-18: "these txt files are useless, stop sending them". Both are on the card, labelled.
    m, req, card = _email_ready_card(tmp_path, monkeypatch)
    text = telegram.visible(card[1])
    assert EMAIL_BODY.split("\n\n")[1] in text                 # shown whole
    assert "Original email\n" in text and "I would reply\n" in text and "📎" not in text
    assert not card[3].get("generated_files")


def test_the_guard_leaves_an_email_cards_addresses_subject_and_bodies_alone_and_takes_out_a_message_id(
        tmp_path, monkeypatch):
    from inkbox_claude.gate import cardids
    m, req, card = _email_ready_card(tmp_path, monkeypatch)
    text = card[1]
    shown = telegram.visible(text)
    assert cardids.find(shown) == []
    assert cardids.guard(text, req) == text                     # nothing on it changes
    for kept in ("dana@example.org", "Subject: Re: Did Maya Ortiz lead the harbor survey?",
                 EMAIL_BODY.split("\n\n")[1], RUN_REPLY["body"].split("\n\n")[1]):
        assert kept in shown
    # A message id or thread id shown anywhere on it is still an identifier, and goes; the rest stays as it is.
    leaked = text.replace("Dana Reyes · email · 10:05 AM",
                          "Dana Reyes · email · 10:05 AM · 18c4f2a9e7b3d1f0a6c5e2b8 · thread_id: 1917")
    fixed = telegram.visible(cardids.guard(leaked, req))
    assert "18c4f2a9e7b3d1f0a6c5e2b8" not in fixed and "1917" not in fixed
    assert "dana@example.org" in fixed and EMAIL_BODY.split("\n\n")[1] in fixed
    assert "Subject: Re: Did Maya Ortiz lead the harbor survey?" in fixed


from tests.test_draft_button import held_reply  # noqa: E402,F401
from tests.test_referent import owner  # noqa: E402,F401
from tests.test_askcard import cards  # noqa: E402,F401
