"""The card states the plan; every header says what it is about and what happened (gate/cardrules.py).

* A suggestion's offer carries `plan` (2 to 5 concrete steps); the card shows header, source line, then the steps
  numbered, and no would_do sentence; the run after Yes gets the same steps; Edit carries his words as a step.
* One header rule for every header the assistant sends: cards, house-format texts, replies, notices, proof.
* The access ask (hosttools.request_access) is filled by the run: header, source, plan, access, why and, for a write,
  the exact write; the inputs are checked before any card is made, and the card is built only from them.
Made-up people, firms and items only."""
from __future__ import annotations

import re

import asyncio
import logging

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardrules, cardtemplates, hosttools, jevagent, ownertext, replystyle
from inkbox_claude.gate import suggestions as sg
from tests.test_gate import make_manager

PLAN = ["Read Sam Ortiz's email of Tuesday in your work mailbox",
        "Pull the Q3 vendor list from the shared Vendors sheet",
        "Draft the reply to Sam with both files attached; you approve before it sends"]
OFFER = {"rests_on": ["mail:m-1"], "from": "Sam Ortiz", "asked": "The Q3 vendor list.", "thing": "request",
         "kind": "work", "title": "Pull the Q3 vendor list for Sam Ortiz",
         "would_do": "Sam asked for the Q3 vendor list; I will pull it and draft the reply.",
         "task": "Pull the Q3 vendor list from the Vendors sheet and draft the reply to Sam with it attached.",
         "why_now": "Sam asked today", "needs": "yes", "deadline": "", "more": "", "plan": PLAN,
         # An offer about an email carries its suggested response (gate/replydraft.py).
         "response": {"to": ["Sam Ortiz <sam@example.org>"], "cc": [], "subject": "Re: Q3 vendors",
                      "body": "Hi Sam,\n\nHere is the Q3 vendor list from the Vendors sheet, attached.\n\nBest,\nRobin"}}
SOURCE = {"key": "m-1", "source": "work-mail", "from": "Sam Ortiz", "when": "Tue, 15 Dec 2026 09:10:00 -0500",
          "subject": "Q3 vendors", "says": "Could you send me the Q3 vendor list?"}

BAD_HEADERS = ["Dana Lee", "Vendor call", "payments-service", "Build proof", "Project completion", "Feed: mail"]
GOOD_HEADERS = ["Dana Lee confirmed her pipeline and asked one question", "No time set yet for the vendor call",
                "payments-service deploy failed at the build step"]


def _validate(offer):
    return sg.validate({"suggestions": [offer], "quiet_reason": ""})


# --- the plan in the schema ---------------------------------------------------------------------------------

def test_the_schema_accepts_a_good_plan():
    assert _validate(OFFER) == []
    assert '"plan"' in sg.SYSTEM and "Bad: ['Look into it'" in sg.OFFER_GUIDE


@pytest.mark.parametrize("plan, says", [
    ("Read it", "must be a list"),
    (["Read Sam's email in your work mailbox"], "2 to 5 steps"),
    ([f"Read item {i} in the shared Vendors sheet" for i in range(6)], "2 to 5 steps"),
    (["Read Sam's email in your work mailbox", ""], "non-empty string"),
    (["Read Sam's email in your work mailbox", 3], "non-empty string"),
    (["Read Sam's email in your work mailbox", "Pull " + "x" * 120], "more than 110"),
    (["Read Sam's email in your work mailbox", "Should I email Sam?"], "a question"),
    (["Read Sam's email in your work mailbox", "Look into it"], "vague verb"),
    (["Read Sam's email in your work mailbox", "Pull the Q3 vendor list for Sam Ortiz"], "only repeats the title"),
])
def test_the_schema_rejects_each_bad_plan_shape(plan, says):
    errs = _validate({**OFFER, "plan": plan})
    assert errs and any(says in e for e in errs), errs


def test_a_missing_plan_breaks_the_schema_and_goes_through_the_one_repair():
    bad = {k: v for k, v in OFFER.items() if k != "plan"}
    assert any("lacks 'plan'" in e for e in _validate(bad))
    calls = []

    async def model(system, prompt):
        calls.append(prompt)
        import json
        return json.dumps({"suggestions": [bad if len(calls) == 1 else OFFER], "quiet_reason": ""})
    items, _, errors = asyncio.run(sg.ask_structured(model, "s", "p"))
    assert len(calls) == 2 and "plan" in calls[1] and errors == [] and items[0]["plan"] == PLAN


# --- the card ------------------------------------------------------------------------------------------------

def _card(offer, where="telegram"):
    item = sg.normalize(offer)
    rec = {**sg.offer_record(item), "sources": [SOURCE]}
    return askcard.suggestion_card(rec, 7, where)


def test_the_card_is_header_source_then_the_original_and_the_reply_with_no_steps():
    rest, markup, full, _ = _card(OFFER)
    lines = [ln for ln in telegram.visible(rest).split("\n") if ln.strip()]
    assert lines[0] == "Suggested task: " + OFFER["title"]
    assert lines[1].startswith("↩ Sam Ortiz · ")
    # A card about an email (gate/cardspec.py): the original was not read here, so its opening as the decision read
    # it under its heading (From who wrote it), then the reply he would send, labelled and laid out as an email; one
    # line says the rest of the original could not be shown. The plan stays in the record, never on the card at rest.
    assert lines[2] == "Original email" and lines[3].startswith("From: Sam Ortiz")
    assert "What I would do" not in lines and not [ln for ln in lines if re.match(r"^\d+\. ", ln)]
    reply = lines.index("I would reply")
    assert lines[reply + 1] == "To: Sam Ortiz <sam@example.org>" and "Message:" in lines and "Hi Sam," in lines
    assert lines[-1].startswith("Could not be shown: the rest of it")
    assert OFFER["would_do"] not in telegram.visible(rest)
    assert [b["text"] for b in markup[0]] == ["Draft", "Edit", "Skip"] and full == ""
    assert askcard.card_problems(rest, markup) == []
    assert askcard.offer_email_data(sg.offer_record(sg.normalize(OFFER)) | {"sources": [SOURCE]}, 7)["steps"] == PLAN


def test_the_card_on_imessage_has_the_same_parts_in_order():
    text, markup, _, _ = _card(OFFER, where="imessage")
    parts = text.split("\n\n")
    assert parts[0] == "Suggested task: " + OFFER["title"] and parts[1].startswith("↩")
    assert parts[2].startswith("Original email\nFrom: ")
    reply = next(i for i, p in enumerate(parts) if p.startswith("I would reply\nTo: "))
    assert parts[reply + 1].startswith("Message:") and markup is None and "1. " + PLAN[0] not in text


def test_a_long_plan_is_trimmed_by_whole_steps():
    steps = [f"Step {i}: read the vendor record number {i} in the shared Vendors sheet" for i in range(5)]
    shown = cardrules.numbered(steps, room=150)
    assert shown.split("\n") == [f"{i + 1}. {s}" for i, s in enumerate(steps)][:len(shown.split("\n"))]
    assert 1 <= len(shown.split("\n")) < 5 and all(s in steps[i] or s.endswith(steps[i]) for i, s in
                                                     enumerate(x.split(". ", 1)[1] for x in shown.split("\n")))


def test_an_offer_from_before_plans_keeps_its_sentence_in_its_record():
    old = {k: v for k, v in OFFER.items() if k != "plan"}
    rest, _, _, _ = askcard.suggestion_card({**old, "sources": [SOURCE]}, 7, "telegram")
    # Its one sentence is its step: kept in the record the card is laid out from, not on the card at rest.
    assert OFFER["would_do"] not in telegram.visible(rest)
    assert askcard.offer_email_data({**old, "sources": [SOURCE]}, 7)["steps"] == [OFFER["would_do"]]


# --- offers built in code ----------------------------------------------------------------------------------

def _plain(verdict):
    facts = {"from": "Sam Ortiz", "says": "Could you send me the Q3 vendor list? Thanks.", "subject": "Q3 vendors",
             "source": "work-mail-server"}
    return sg.plain_offer({"facts": facts, "verdict": verdict, "ref": "mail:m-1", "source": "mail", "item": {},
                           "response": OFFER["response"]})


@pytest.mark.parametrize("verdict", [{"action": "Pull the Q3 vendor list from the Vendors sheet"},
                                     {"task": "Reply to Sam with the Q3 vendor list"}, {}])
def test_the_code_made_direct_ask_card_carries_a_plan(verdict):
    offer = _plain(verdict)
    assert cardrules.PLAN_MIN <= len(offer["plan"]) <= cardrules.PLAN_MAX
    assert cardrules.plan_problems(offer["plan"], title=offer["title"]) == []
    assert not cardrules.header_problem(offer["title"])


def test_goal_todo_and_wait_offers_carry_a_plan(tmp_path, monkeypatch):
    seen = []

    async def offer(manager, item, **kw):
        one = sg.structured(item)          # the same validation as the model's
        seen.append(one)
        return []
    monkeypatch.setattr(sg, "offer", offer)
    from inkbox_claude.gate import deps, goalbeat, goals, todos
    m, _ = make_manager(tmp_path)
    # the wait card
    asyncio.run(deps._offer_held(m, {"id": 3, "waiter": "task:1", "target": "task:2"}))
    # the to-do card
    monkeypatch.setattr(todos, "forwarding", lambda: True)
    monkeypatch.setattr(todos, "get", lambda store, i: {"id": 5, "path": "owner", "title": "Send Kim the deck",
                                                       "item": {"source": "work-mail", "kind": "reply"},
                                                       "origin": {"who": "Kim Park"}, "closed_at": None})
    monkeypatch.setattr(todos, "_claim", lambda *a, **k: True)
    monkeypatch.setattr(todos, "_not_wanted", lambda *a, **k: False)
    monkeypatch.setattr(todos, "_set", lambda *a, **k: None)
    asyncio.run(todos.forward(m, 5))
    # the goal card
    g = {"id": 9, "title": "Close the Harbor deal", "blocker_detail": {}}
    monkeypatch.setattr(goalbeat, "_recently_asked", lambda *a: False)
    monkeypatch.setattr(goalbeat, "blocked_waiting", lambda *a: [g])
    monkeypatch.setattr(goalbeat, "blocker_key", lambda g: "k")

    async def phrase(manager, g):
        return {"who": "assistant", "title": "Draft the Harbor term sheet", "text": "I can draft it.",
                "task": "Draft the Harbor term sheet from the deal notes and send it to me."}
    monkeypatch.setattr(goalbeat, "phrase", phrase)
    monkeypatch.setattr(goals, "_set", lambda *a, **k: None)
    asyncio.run(goalbeat.ask_blocked(m))
    assert len(seen) == 3
    for one in seen:
        assert len(one["plan"]) >= 2 and "your yes" in one["plan"][-1] or "nothing is sent" in one["plan"][-1]


# --- the run after Yes, and Edit ------------------------------------------------------------------------------

def test_the_run_after_yes_is_given_the_steps_he_saw():
    prompt = sg.run_prompt(OFFER["task"], PLAN)
    assert prompt.startswith(OFFER["task"]) and sg.PLAN_HEAD in prompt
    assert all(f"{i + 1}. {s}" in prompt for i, s in enumerate(PLAN))


def test_edit_carries_his_words_as_a_step_before_the_last():
    plan = sg.plan_after_edit(list(PLAN), "only the top 20 vendors")
    assert plan[-1] == PLAN[-1] and plan[-2] == "Apply your change: only the top 20 vendors"
    assert cardrules.plan_problems(plan, title=OFFER["title"]) == []
    five = sg.plan_after_edit([f"Read vendor file {i} in the shared Vendors folder" for i in range(5)], "skip 3")
    assert len(five) == cardrules.PLAN_MAX and five[-2].endswith("skip 3")


# --- the header rule -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", BAD_HEADERS)
def test_each_failing_header_shape_is_caught_and_rebuilt(bad, caplog):
    assert cardrules.header_problem(bad)
    caplog.set_level(logging.WARNING)
    made = cardrules.fixed_header(bad, "The vendor call has no time yet and Dana asked twice.", where="test")
    assert made != bad and not cardrules.header_problem(made)
    assert any("[headers]" in r.getMessage() and bad in r.getMessage() for r in caplog.records)
    # with nothing to rebuild from but the header itself, it is still never dropped
    alone = cardrules.fixed_header(bad, "", kind="done")
    assert alone and not cardrules.header_problem(alone)


@pytest.mark.parametrize("good", GOOD_HEADERS)
def test_a_good_header_passes_untouched(good):
    assert cardrules.header_problem(good) == "" and cardrules.fixed_header(good, "anything") == good


def test_the_rule_runs_on_the_house_format_texts():
    text = ownertext.compose("timer", "Vendor call", body="The vendor call moved to Friday at 2 PM.")
    assert text.split("\n\n")[0] == "The vendor call moved to Friday at 2 PM"
    ok = ownertext.compose("done", "payments-service deploy failed at the build step", body="x")
    assert ok.split("\n\n")[0] == "payments-service deploy failed at the build step"


def test_the_rule_runs_on_a_runs_reply():
    text, _ = replystyle.prepare("<b>Project completion</b>\n\nThe Harbor project shipped on Monday.\n\n• one",
                                 "telegram", {})
    assert text.startswith("<b>The Harbor project shipped on Monday</b>")
    same, _ = replystyle.prepare(f"<b>{GOOD_HEADERS[0]}</b>\n\nShe asked about Q3.", "telegram", {})
    assert same.startswith(f"<b>{GOOD_HEADERS[0]}</b>")
    assert "4 to 10 words" in replystyle.RULE


def test_the_rule_runs_on_notices_to_the_owner(tmp_path):
    m, out = make_manager(tmp_path)
    asyncio.run(m.send_to_approver("<b>Feed: mail</b>\n\nThree new emails arrived from Kim Park this morning.",
                                   kind="notice"))
    sent = out[-1][1]
    assert "Feed: mail" not in sent and "Three new emails arrived from Kim Park this morning" in sent.split("\n")[0]


def test_the_rule_runs_on_card_headlines():
    from types import SimpleNamespace
    req = SimpleNamespace(id=4, summary="Suggestion: Dana Lee", status={}, sender_name="", original_message="")
    fixed = cardtemplates.checked("Dana Lee", req=req, kind="suggestion", log=False,
                                  body="Dana Lee confirmed her pipeline and asked one question.")
    assert fixed == GOOD_HEADERS[0]
    assert cardtemplates.checked("Email Sam Rivera", req=req, kind="email", log=False) == "Email Sam Rivera"
    assert not cardrules.header_problem(cardtemplates.checked("Vendor call", req=req, kind="request", log=False))


def test_the_rule_is_in_the_guidance_writers_get():
    from inkbox_claude.gate import proof
    assert "4 to 10 words" in sg.OFFER_GUIDE and "4 to 10 words" in proof.RULE
    assert "4 to 10 words" in hosttools.ACCESS_RULES


# --- the access ask -------------------------------------------------------------------------------------------

FORM = {"header": "Send Dana Lee the signed vendor contract", "source": "Email from Dana Lee, today 4:55 PM",
        "plan": ["Read Dana Lee's email of today in your work mailbox",
                 "Found the signed contract in the shared Vendors folder",
                 "Send the reply below to Dana Lee once you allow it"]}
WRITE = {"action": "send", "target": "Dana Lee", "subject": "Signed contract",
         "content": "Hi Dana, the signed contract is attached. Best, Sam", "attachments": ["contract-signed.pdf"]}


_N = iter(range(1, 1000))


def _req(m, scopes=("host_read",)):
    return m.store.create_request(chat_id=f"c{next(_N)}", sender="kim@example.com", sender_name="Kim Park", mode="email",
                                  subject="", original_message="send Dana the contract", summary="Send Dana the contract",
                                  scopes=list(scopes), prompt="send Dana the contract", state="running",
                                  task_id=m.store.create_task("send Dana the contract")["id"])


def _write_scope():
    from inkbox_claude.gate.scopes import SCOPES
    return next(n for n, s in SCOPES.items() if not s.get("read", True) and n in hosttools.access_choices(
        type("R", (), {"status": {}, "scopes": ["host_read"]})()))


def _read_scope():
    from inkbox_claude.gate.scopes import SCOPES
    return next(n for n, s in SCOPES.items() if s.get("read", True) and n in hosttools.access_choices(
        type("R", (), {"status": {}, "scopes": ["host_read"]})()))


def test_the_schema_has_the_card_inputs_and_the_second_agent_declares_the_same():
    sch = hosttools.REQUEST_ACCESS_SCHEMA
    assert sch["required"] == ["header", "source", "plan", "access", "why"]
    assert set(sch["properties"]["write"]["properties"]) == {"action", "target", "subject", "content", "attachments"}
    one = jevagent.VIRTUAL_TOOLS["mcp__host__request_access"]
    assert one["schema"] is sch and hosttools.ACCESS_RULES in one["description"]
    desc = hosttools.access_description(type("R", (), {"status": {}, "scopes": ["host_read"]})())
    for word in ("header:", "source:", "plan:", "access:", "why:", "write:", "Good:", "Bad:", "You can ask for:",
                 "exactly the write shown", "stop and say you are waiting"):
        assert word in desc


@pytest.mark.parametrize("change, says", [
    ({"header": "Vendor contract"}, "header is no verb or outcome"),
    ({"header": ""}, "header is missing"),
    ({"source": ""}, "source is missing"),
    ({"plan": ["Handle the request"]}, "plan must have 2 to 5 steps"),
    ({"plan": ["Read Dana Lee's email of today in your work mailbox", "Send it?"]}, "plan[1] is a question"),
])
def test_each_broken_input_is_named_to_the_run_and_does_not_count_as_an_ask(tmp_path, change, says):
    m, _ = make_manager(tmp_path)
    req = _req(m)
    out = hosttools.request_access({**FORM, **change, "access": [_read_scope()], "why": "Needed to read it."}, m, req)
    assert out.startswith("Not asked yet; call request_access again with these fixed:") and says in out, out
    st = m.store.get_request(req.id).status
    assert not st.get("access_request") and not st.get("access_ask_count")


def test_a_write_access_needs_the_exact_write(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _req(m)
    name = _write_scope()
    out = hosttools.request_access({**FORM, "access": [name], "why": "This run cannot send email."}, m, req)
    assert "write is missing" in out
    out = hosttools.request_access({**FORM, "access": [name], "why": "This run cannot send email.",
                                    "write": {**WRITE, "content": ""}}, m, _req(m))
    assert "write.content is missing" in out


def test_a_read_only_access_ask_needs_no_write(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _req(m)
    assert "Asked." in hosttools.request_access({**FORM, "access": [_read_scope()], "why": "To read it."}, m, req)
    ask = m.store.get_request(req.id).status["access_request"]
    assert ask["header"] == FORM["header"] and ask["plan"] == FORM["plan"] and "write" not in ask


def test_after_two_failed_tries_the_card_is_built_by_code(tmp_path, caplog):
    m, _ = make_manager(tmp_path)
    req = _req(m)
    bad = {**FORM, "header": "Contract", "access": [_read_scope()], "why": "To read it."}
    assert hosttools.request_access(bad, m, req).startswith("Not asked yet")
    caplog.set_level(logging.WARNING)
    assert "Asked." in hosttools.request_access(bad, m, req)
    ask = m.store.get_request(req.id).status["access_request"]
    assert not cardrules.header_problem(ask["header"]) and ask["source"] == FORM["source"] and ask["plan"] == FORM["plan"]
    assert any("broke the rules twice" in r.getMessage() for r in caplog.records)


def test_the_access_card_order_and_the_write_word_for_word(tmp_path):
    m, _ = make_manager(tmp_path)
    req = _req(m)
    name = _write_scope()
    assert "Asked." in hosttools.request_access({**FORM, "access": [name], "why": "This run cannot send email.",
                                                 "write": WRITE}, m, req)
    req = m.store.get_request(req.id)
    rest, markup, full, _ = askcard.render_card("", req.id, "telegram", req=req, manager=m)
    lines = [ln for ln in telegram.visible(rest).split("\n") if ln.strip()]
    assert lines[0] == FORM["header"]
    assert lines[1] == "↩ " + FORM["source"]
    assert lines[2:5] == [f"{i + 1}. {s}" for i, s in enumerate(FORM["plan"])]
    # The write is laid out like an email (gate/emailcard.py): its headers, one blank line, its words as written.
    assert lines[5:9] == ["To: Dana Lee", "Subject: Signed contract", WRITE["content"], "📎 contract-signed.pdf"]
    assert "Subject: Signed contract\n\n" + WRITE["content"] in telegram.visible(rest)
    assert lines[9].startswith("🔑 ") and len(lines) == 10
    assert markup and markup[-1][0]["callback_data"] == f"ask:{req.id}:yes"
    long_words = "Hi Dana, " + "the terms are below. " * 60
    req2 = _req(m)
    hosttools.request_access({**FORM, "access": [name], "why": "This run cannot send email.",
                              "write": {**WRITE, "content": long_words}}, m, req2)
    req2 = m.store.get_request(req2.id)
    rest, markup, full, _ = askcard.render_card("", req2.id, "telegram", req=req2, manager=m)
    # An email that fits the card with the rest of it is shown whole (the owner: an email on a card is the email).
    assert long_words.strip() in telegram.visible(rest)
    assert not any(b["callback_data"].endswith(":more") for row in markup for b in row)     # nothing is folded


# --- a schedule's result notice keeps its name -----------------------------------------------------------------

def test_a_long_schedule_name_with_a_long_result_keeps_the_whole_name_and_shortens_the_result():
    from inkbox_claude.gate import schedules
    from inkbox_claude.gate.cardtemplates import HEADLINE_MAX
    name = "Weekly check of the shared vendor pricing sheet for every supplier we track"
    result = ("The unit price of the standard steel bracket rose from four dollars to four dollars and twenty "
              "cents since last week.")
    head = schedules._result_header(name, result)
    assert head.startswith(name + ": ") and len(head) <= HEADLINE_MAX
    shown = head[len(name) + 2:]
    assert shown and result.startswith(shown) and result[len(shown)] == " "      # cut on a word boundary
    text = ownertext.compose("timer", head, body=result, checked=True)
    assert text.split("\n\n")[0] == head and result in text                      # the whole result stays below
    short = schedules._result_header("Team total watch", "Total went from $4,027.39 to $4,922.45.")
    assert short == "Team total watch: Total went from $4,027.39 to $4,922.45"     # past 10 words, still whole


def test_a_schedule_name_past_the_cap_stays_whole_and_the_result_opens_the_body():
    from inkbox_claude.gate import schedules
    from inkbox_claude.gate.cardtemplates import HEADLINE_MAX
    name = "Every morning read the shared vendor pricing sheet and compare each supplier's quote with last week"
    assert len(name) > HEADLINE_MAX
    head = schedules._result_header(name, "Two quotes went up.")
    assert head == name
    text = ownertext.compose("timer", head, body="Two quotes went up.", checked=True)
    assert text.split("\n\n")[:2] == [name, "Two quotes went up."]
