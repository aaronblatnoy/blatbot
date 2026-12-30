"""A suggestion to reply to someone never reaches him without the reply drafted in it (gate/cardspec.py reply rules).

The owner, 2026-12-19: "When you suggest to reply to an email, the draft has to be in the message. This needs to be a
deterministic structured feature, that the bot is INCAPABLE of serving me a suggestion to respond to an email without
actually drafting the response." And of the same card: "And it doesn't say the original message."

The card that reached him: a website contact-form message, its sender shown as "An update", its words with no
heading, then "1. Tried to prepare this first; it could not be done ... 4. Draft an email reply ... 5. Show you the
draft here" behind a Draft button. Underneath, the run had written the reply (held second, after a page visit that was
held first); the check judged the page visit, failed the run twice, and the fallback offer went out with no draft.

Invented people, addresses and sources only; nothing is sent anywhere.
"""
from __future__ import annotations

import ast
import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, cardspec, feedspecs, outcomes, ownerroute, permhook, prepare, readycard,
                                replydraft, replynotice, settings, suggestions as sg)
from tests.loop_source import ROOT, SENDER, Inventory
from tests.test_owner_channel import build
from tests.test_prepare import manager  # noqa: F401

SOURCE = "site_contacts"
FORM = "Example Club contact form"     # where the form's messages are sent (feedspecs.SENT_TO): its To line
WHEN = "2026-12-19T00:50:00+00:00"
WORDS = ("Hi, I am a first-year student and would love to get involved. Is there an application, or can I come to "
         "the next meeting? Thanks, Sam")
ITEM = {"key": f"{SOURCE}:c-1", "title": WORDS[:240], "when": WHEN,
        "detail": "Sam; Ortiz; sam.ortiz@example.org; Example College", "from": "Sam Ortiz",
        "from_address": "sam.ortiz@example.org", "gist": WORDS[:400], "message": WORDS, feedspecs.SENT_TO: FORM}
REPLY = ("Hi Sam,\n\nThanks for reaching out. There is no application: come to our next meeting on Tuesday at six "
         "and we will get you set up.\n\nBest,\nAlex")
SEND_REPLY = {"tool": outcomes.SEND_TOOL,
              "args": {"to": "Sam Ortiz <sam.ortiz@example.org>", "surface": "email",
                       "subject": "Re: Getting involved", "text": REPLY},
              "run_access": "inside", "why": "Sam asked how to join.",
              "ready": {"header": "Reply to Sam Ortiz about getting involved is ready",
                        "source": "Sam Ortiz · contact form · 7:50 PM",
                        "plan": ["Read Sam Ortiz's message from the site's contact form",
                                 "Checked how new members join in the notes", "Wrote the reply below"],
                        "options": ["send", "draft"]}}
PAGE_READ = {"tool": "mcp__playwright__browser_navigate", "args": {"url": "https://www.example.org/join"},
             "run_access": "inside"}
PLAN_STEPS = [readycard.COULD_NOT_PREPARE, "Read Sam Ortiz's message in the site's admin",
              "Draft an email reply to sam.ortiz@example.org answering his question",
              "Show you the draft here; nothing goes out without your approval"]
TONIGHT = {"kind": "reply", "thing": "request", "title": "Reply to Sam Ortiz about getting involved",
           "text": "Sam asked how to get involved; I will draft a reply.", "task": "Draft an email reply to Sam Ortiz.",
           "why": "Sam asked tonight", "refs": [f"{SOURCE}:{ITEM['key']}"], "writes": ["draft"],
           "plan": PLAN_STEPS, "needs": "yes",
           "sources": [{"key": ITEM["key"], "source": SOURCE, "from": prepare.NO_ONE, "when": WHEN, "says": WORDS}]}
OFFER = {"kind": "reply", "title": "Reply to Sam Ortiz about getting involved", "would_do": "I drafted a reply to Sam.",
         "text": "I drafted a reply to Sam.", "task": "Reply to Sam Ortiz.", "why": "Sam asked tonight",
         "refs": [], "plan": ["Read Sam Ortiz's message", "Wrote the reply below; you approve before it sends"],
         "needs": "yes", "writes": ["draft"],
         "sources": [{"key": ITEM["key"], "source": SOURCE, "from": "Sam Ortiz", "when": WHEN, "says": WORDS,
                      "from_address": "sam.ortiz@example.org"}],
         "response": {"to": ["Sam Ortiz <sam.ortiz@example.org>"], "cc": [], "subject": "Re: Getting involved",
                      "body": REPLY}}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    monkeypatch.setenv("GATE_SUGGESTIONS", "1")
    monkeypatch.setenv("PREPARE_CHECK", "1")
    # The site's contact form, as the instance configures it: where its messages are sent is its own name.
    real = feedspecs.by_name
    form = feedspecs.contact_spec("site", "site-admin", "site_list_contact_requests", FORM)
    assert form.name == SOURCE
    monkeypatch.setattr(feedspecs, "by_name", lambda: {**real(), form.name: form})
    settings.invalidate()
    yield
    settings.invalidate()


def _real(tmp_path, monkeypatch):
    m, channel = build(tmp_path, monkeypatch)
    monkeypatch.setattr(ownerroute, "telegram_ready", lambda mgr: True)
    assert sg._ensure(m.store)
    return m, channel


def _offer_request(m, offer):
    return sg._record(m.store, "test", dict(offer), sg._shared_task(m.store))


def _cards(channel, rid=None):
    return [c for c in channel.sent if c[3].get("ask_request_id") and (rid is None or c[3]["ask_request_id"] == rid)]


def _shown(text):
    return telegram.visible(text)


def _reply_facts(**kw):
    out = {"label": cardspec.ORIGINAL_MESSAGE, "from": "Sam Ortiz", "to": FORM, "when": WHEN, "original": WORDS,
           "response": dict(OFFER["response"]), "bundled": False}
    out.update(kw)
    return out


def _good_card(**kw):
    """A card about a person's message laid out by the one builder, with its original and its draft reply."""
    from inkbox_claude.gate import emailcard
    data = {"kind": "email offer", "rid": 5, "header": "Reply to Sam Ortiz about getting involved",
            "source": "Sam Ortiz · contact form · Fri 12/18 7:50 PM",
            "original": emailcard.message(frm="Sam Ortiz <sam.ortiz@example.org>", to=FORM, date=WHEN, body=WORDS),
            "original_label": cardspec.ORIGINAL_MESSAGE,
            "response": replydraft.as_message(dict(OFFER["response"])), "steps": OFFER["plan"], "notes": [],
            "writes": [{"label": "Draft", "data": "ask:5:yes"}]}
    data.update(kw)
    return cardspec.email_card(data, "telegram")


# ---------------------------------------------------------------------------------------------
# (A) the one check, at the one send point
# ---------------------------------------------------------------------------------------------

def test_tonights_card_is_refused_by_the_send_point_and_he_gets_the_plain_notice(tmp_path, monkeypatch):
    m, channel = _real(tmp_path, monkeypatch)
    tries = []

    async def down(system, prompt):
        tries.append(1)
        raise RuntimeError("the model is down")
    monkeypatch.setattr(prepare, "ask_model", down)
    req = _offer_request(m, sg.structured(dict(TONIGHT)))
    assert cardspec.reply_of(m, m.store.get_request(req.id)) is not None      # read from its record: a reply
    # The send point first drafts the reply it lacks (asked twice); with none, no card, and the plain notice.
    asyncio.run(m.send_to_approver(sg.message_for(req.id, TONIGHT["text"]), kind="proactive", ask=req.id,
                                   topic="suggestions", channel="telegram"))
    assert len(tries) == replydraft.DIRECT_TRIES
    assert _cards(channel) == []                                              # no card for any request
    assert sg.get(m.store, req.id)["status"] == "failed"                      # no suggestion is left open for it
    assert len(channel.sent) == 1                                             # the plain notice, once
    notice = _shown(channel.sent[0][1])
    assert "could not be drafted" in notice and "Draft an email reply" not in notice
    assert channel.sent[0][3].get("reply_action", "").startswith("Draft the reply to")


def test_the_same_card_through_the_raw_send_is_refused_too(tmp_path, monkeypatch):
    m, channel = _real(tmp_path, monkeypatch)
    req = _offer_request(m, sg.structured(dict(TONIGHT)))
    target, meta = ownerroute.targets(m)["telegram"]
    text, _markup, _full, _ = askcard.render_card(sg.message_for(req.id, TONIGHT["text"]), req.id, "telegram",
                                                  req=m.store.get_request(req.id), manager=m)
    got = asyncio.run(m.send(target, text, "telegram", {**meta, "ask_request_id": req.id}, kind="proactive"))
    assert isinstance(got, dict) and got.get("suppressed") and got.get("refused")
    assert _cards(channel, req.id) == []


def test_the_card_check_refuses_rather_than_sending_what_there_is(tmp_path, monkeypatch):
    # askcard.rerender and manager.send_to_approver both lay a card out through cardspec.checked.
    m, _channel = _real(tmp_path, monkeypatch)
    req = _offer_request(m, sg.structured(dict(TONIGHT)))
    with pytest.raises(cardspec.ReplyRefused):
        cardspec.checked(m, m.store.get_request(req.id), "anything", [], [])


@pytest.mark.parametrize("body,rule", [
    ("", "no draft"), ("   \n ", "no draft"),
    ("Draft an email reply to Sam answering his question and explaining how to get involved", "bad draft"),
    ("Show you the draft here; nothing goes out without your approval", "bad draft"),
    ("Hi Sam, [TODO] [reply] Best", "bad draft"),
    ("I would draft a short note telling him to come on Tuesday", "bad draft"),
])
def test_a_draft_that_is_not_a_reply_is_refused(body, rule):
    text, _ = _good_card()
    resp = {**OFFER["response"], "body": body}
    problems = cardspec.reply_problems("email offer", text, _reply_facts(response=resp))
    assert any(p.startswith(cardspec.REPLY_RULES[rule].split("{")[0]) for p in problems), problems


def test_the_card_with_its_original_and_its_draft_keeps_every_reply_rule():
    text, buttons = _good_card()
    assert cardspec.reply_problems("email offer", text, _reply_facts()) == []
    assert cardspec.validate("email offer", text, buttons, [], reply=_reply_facts()) == []
    lines = [ln for ln in _shown(text).split("\n") if ln.strip()]
    at = lines.index(cardspec.ORIGINAL_MESSAGE)
    assert lines[at + 1] == "From: Sam Ortiz <sam.ortiz@example.org>" and lines[at + 2] == f"To: {FORM}"
    assert lines[at + 3].startswith("Date: ")
    assert lines.index(cardspec.REPLY_HEADING) > at


def test_the_original_must_be_there_named_by_its_writer_and_labelled():
    text, _ = _good_card()
    assert cardspec.REPLY_RULES["no original"] in cardspec.reply_problems("email offer", text,
                                                                          _reply_facts(original=""))
    generic = cardspec.reply_problems("email offer", text, _reply_facts(**{"from": prepare.NO_ONE}))
    assert any("generic word" in p for p in generic)
    from inkbox_claude.gate import emailcard
    nameless, _ = _good_card(original=emailcard.message(frm=prepare.NO_ONE, to=FORM, date=WHEN, body=WORDS))
    assert any("generic word" in p for p in cardspec.reply_problems("email offer", nameless, _reply_facts()))
    as_email, _ = _good_card(original_label=cardspec.ORIGINAL)
    assert any("labelled" in p for p in cardspec.reply_problems("email offer", as_email, _reply_facts()))
    no_date, _ = _good_card(original=emailcard.message(frm="Sam Ortiz <sam.ortiz@example.org>", to=FORM,
                                                       body=WORDS))
    assert cardspec.REPLY_RULES["no when"] in cardspec.reply_problems("email offer", no_date, _reply_facts())
    plan, _ = _good_card(steps=PLAN_STEPS)
    # The steps are not on a suggested task's card at rest; a line saying the work could not be prepared still fails.
    assert cardspec.REPLY_RULES["could not prepare"] not in cardspec.reply_problems("email offer", plan, _reply_facts())
    said = plan + "\n\n" + PLAN_STEPS[0]
    assert cardspec.REPLY_RULES["could not prepare"] in cardspec.reply_problems("email offer", said, _reply_facts())


def test_every_offer_has_a_card_of_its_own(tmp_path, monkeypatch):
    m, channel = _real(tmp_path, monkeypatch)
    prep = sg.structured({"kind": "work", "writes": ["post"], "title": "Post the Tuesday meeting agenda",
                          "text": "I will post the agenda.", "task": "Post the agenda on the team board.",
                          "why": "Tuesday", "refs": [],
                          "plan": ["Read the Tuesday agenda in your calendar", "Post the agenda on the team board"]})
    reply = sg.structured(dict(OFFER))
    sent = asyncio.run(sg._deliver(m, "test", [reply, prep]))
    assert len(sent) == 2 and len(_cards(channel)) == 2                         # each on its own card
    # A card of offers that carried a reply anyway is refused (its record says so: suggestionrecord bundle).
    first = m.store.get_request(sent[1])
    first.status[sg.BUNDLE] = [{"id": 1, "kind": "reply"}, {"id": 2, "kind": "prep"}]
    assert cardspec.reply_of(m, first)["bundled"] is True


# ---------------------------------------------------------------------------------------------
# (B) the fallback never drops the draft
# ---------------------------------------------------------------------------------------------

def _contact_request(m, *, offer=None):
    item = dict(ITEM)
    rows = sg._rows(m.store, "SELECT id FROM tasks WHERE title=?", ("Prepared actions",))
    tid = rows[0]["id"] if rows else m.store.create_task("Prepared actions", [])["id"]
    task = "Draft an email reply to Sam Ortiz answering how to get involved."
    req, _ = m.store.create_prepared_request(
        source=SOURCE, item=item, task=task, kind="reply",
        prompt=prepare.prompt_for(SOURCE, item, task, kind="reply", ready=True),
        scopes=prepare.standing_scopes(), task_id=tid, limit=100,
        prepare_extra={"arrive": {"ref": f"{SOURCE}:{ITEM['key']}", "offer": dict(offer or TONIGHT), "direct": True,
                                  "origin": {"kind": "timer", "source": SOURCE}},
                       "original": __import__("inkbox_claude.gate.originals", fromlist=["x"]).person_original(item)})
    m.store.set_state(req.id, "running")
    return m.store.get_request(req.id)


def _hold(m, req, held, more=()):
    """The run's record exactly as the live one was: what it held, and what came after it."""
    fresh = m.store.get_request(req.id)
    p = dict(fresh.status["prepare"])
    p["held"] = dict(held)
    if more:
        p["more"] = [dict(x) for x in more]
    m.store.put_status(req.id, "prepare", p)
    return m.store.get_request(req.id)


def test_a_page_visit_is_a_read_and_is_never_held(manager):
    assert prepare.is_read(PAGE_READ["tool"], PAGE_READ["args"])
    assert not prepare.is_read("mcp__playwright__browser_click", {"element": "Submit"})
    req = _contact_request(manager)
    got = permhook.decide(req, PAGE_READ["tool"], PAGE_READ["args"], {PAGE_READ["tool"]}, from_owner=True,
                          protected=[], manager=manager, confirm_sends=True, owner_handle=lambda *a: False)
    assert got[0] == "allow"
    assert not manager.store.get_request(req.id).status["prepare"].get("held")


def test_a_run_that_held_a_read_then_the_reply_passes_and_its_reply_is_the_draft(manager, monkeypatch):
    judged = []

    async def check(source, p, held):
        judged.append(held["tool"])
        return {"ok": held["tool"] == outcomes.SEND_TOOL, "why": "the reply answers the message"}
    monkeypatch.setattr(prepare, "check", check)
    req = _hold(manager, _contact_request(manager), PAGE_READ, [SEND_REPLY])
    asyncio.run(prepare.finish(manager, req, {"ok": True}))
    assert judged == [outcomes.SEND_TOOL]                     # the reply was judged, never the page visit
    fresh = manager.store.get_request(req.id)
    assert fresh.state == "pending" and fresh.status["confirm"]["tool"] == outcomes.SEND_TOOL
    assert fresh.status["prepare"]["held"]["tool"] == outcomes.SEND_TOOL and not fresh.status["prepare"].get("more")
    assert readycard.card_response(fresh)["body"] == REPLY
    shown, markup, _opened, _ = askcard.render_card("", req.id, "telegram", req=fresh, manager=manager)
    reply = cardspec.reply_of(manager, fresh)
    assert cardspec.reply_problems(cardspec.kind_of(fresh), shown, reply) == []
    text = _shown(shown)
    assert cardspec.ORIGINAL_MESSAGE in text and "From: Sam Ortiz <sam.ortiz@example.org>" in text
    from inkbox_claude.instance import ASSISTANT_EMAIL
    if ASSISTANT_EMAIL:
        assert f"From: {ASSISTANT_EMAIL}" in text                # the account it goes out from, as a value
    assert [b["text"] for row in markup for b in row][0] == "Send"
    assert readycard.COULD_NOT_PREPARE not in text


def test_a_failed_check_keeps_the_runs_reply_as_the_draft(manager, monkeypatch):
    monkeypatch.setattr(prepare, "check", AsyncMock(return_value={"ok": False, "why": "it does not draft the reply"}))
    monkeypatch.setattr(prepare, "_reprepare",
                        lambda mgr, req, status, **k: mgr.store.set_state(req.id, "running", status=status))
    req = _hold(manager, _contact_request(manager), PAGE_READ, [SEND_REPLY])
    asyncio.run(prepare.finish(manager, req, {"ok": True}))           # judged, failed, prepared once more
    manager.send_to_approver.assert_not_awaited()
    req = _hold(manager, req, PAGE_READ, [SEND_REPLY])
    asyncio.run(prepare.finish(manager, req, {"ok": True}))           # failed again
    assert manager.send_to_approver.await_count == 1
    text = _shown(manager.send_to_approver.call_args.args[0])
    assert REPLY.split("\n")[2][:40] in text                          # the run's own reply is the draft
    assert replydraft.UNVERIFIED.format(why="it does not draft the reply") in text
    assert cardspec.ORIGINAL_MESSAGE in text and "From: Sam Ortiz" in text
    assert readycard.COULD_NOT_PREPARE not in text
    assert sg._rows(manager.store, "SELECT id FROM suggestions") == []      # never the offer without its draft


def test_with_no_reply_from_the_run_the_direct_draft_fills_it(manager, monkeypatch):
    asks = []

    async def ask(system, prompt):
        asks.append(prompt)
        return json.dumps({"response": dict(OFFER["response"])})
    monkeypatch.setattr(prepare, "ask_model", ask)
    req = _contact_request(manager)
    asyncio.run(prepare.finish(manager, req, {"ok": False}))          # the run failed and held nothing
    assert len(asks) == 1 and "Sam Ortiz" in asks[0] and "first-year student" in asks[0]
    assert manager.send_to_approver.await_count == 1
    fresh = manager.store.get_request(req.id)
    shown, markup, _o, _ = askcard.render_card("", req.id, "telegram", req=fresh, manager=manager)
    text = _shown(shown)
    assert cardspec.reply_problems(cardspec.kind_of(fresh), shown, cardspec.reply_of(manager, fresh)) == []
    assert "Tuesday at six" in text and readycard.COULD_NOT_PREPARE not in text
    # No account is set for replies to this source: said as the From value, and no button would guess one.
    assert f"From: {readycard.NO_ACCOUNT}" in text
    labels = [b["text"] for row in markup or [] for b in row]
    assert labels == ["Edit", "Skip"] and "Draft" not in labels and "Send" not in labels
    assert sg._rows(manager.store, "SELECT id FROM suggestions") == []


def test_when_the_direct_draft_fails_twice_he_gets_the_plain_notice_and_no_suggestion(manager, monkeypatch):
    calls = []

    async def down(system, prompt):
        calls.append(1)
        raise RuntimeError("the model is down")
    monkeypatch.setattr(prepare, "ask_model", down)
    req = _contact_request(manager)
    asyncio.run(prepare.finish(manager, req, {"ok": False}))
    assert len(calls) == replydraft.DIRECT_TRIES == 2
    assert manager.send_to_approver.await_count == 1
    call = manager.send_to_approver.call_args
    assert not call.kwargs.get("ask")                                  # not a card for any request
    text = _shown(call.args[0])
    assert text.startswith("Reply to Sam Ortiz about") and "could not be drafted" in text.split("\n")[0]
    assert cardspec.ORIGINAL_MESSAGE in text and WORDS in text and "Could not be drafted:" in text
    assert call.kwargs["buttons"][0][0]["callback_data"] == "offer:o0"
    assert call.kwargs["extra_meta"]["reply_action"] == replynotice.again_action("Sam Ortiz")
    assert sg._rows(manager.store, "SELECT id FROM suggestions") == []
    assert manager.store.get_request(req.id).state == "done"


def test_an_offer_with_no_draft_gets_one_before_it_is_sent(tmp_path, monkeypatch):
    m, channel = _real(tmp_path, monkeypatch)

    async def ask(system, prompt):
        return json.dumps({"response": dict(OFFER["response"])})
    monkeypatch.setattr(prepare, "ask_model", ask)
    bare = {**sg.normalize({**OFFER, "response": None}), "sources": list(OFFER["sources"])}
    assert "response" not in bare
    sent = asyncio.run(sg._deliver(m, "test", [bare]))
    assert len(sent) == 1
    target, text, mode, meta = _cards(channel)[0]
    shown = _shown(text)
    assert cardspec.REPLY_HEADING in shown and "Tuesday at six" in shown and cardspec.ORIGINAL_MESSAGE in shown


def test_the_notice_is_never_built_by_the_suggestion_path():
    # The notice carries no ask and no suggestion; nothing in it records, delivers or lays out a suggestion.
    src = (ROOT / "inkbox_claude/gate/replynotice.py").read_text()
    tree = ast.parse(src)
    called = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
              for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not called & {"_record", "_deliver", "_deliver_together", "offer", "email_card", "render_card"}
    sends = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "send_to_approver"]
    assert sends and all(not any(k.arg == "ask" for k in n.keywords) for n in sends)
    assert cardspec.reply_of(None, None) is None


# ---------------------------------------------------------------------------------------------
# a message from a source that is not a mailbox, with a person's address, is answered like an email
# ---------------------------------------------------------------------------------------------

def test_a_contact_form_message_names_its_writer_and_is_answered_like_an_email():
    spec = feedspecs.contact_spec("site", "site-admin", "site_list_contact_requests")
    raw = json.dumps({"data": [{"id": "c-1", "firstName": "Sam", "lastName": "Ortiz",
                                "email": "sam.ortiz@example.org", "company": "Example College",
                                "message": WORDS, "createdAt": WHEN}]})
    item = feedspecs.items_from(spec, raw, time.time())[0]
    assert item["from"] == "Sam Ortiz" and item["from_address"] == "sam.ortiz@example.org"
    assert item["message"] == WORDS                                    # whole, never the 240-character title
    assert prepare.item_who(item, spec.name) == "Sam Ortiz" != prepare.NO_ONE
    assert replydraft.about_email(spec.name, item) and replydraft.person_message(spec.name, item)
    assert not replydraft.person_message(spec.name, {**item, "from_address": ""})
    facts = sg.item_facts(None, spec.name, item, ref=f"{spec.name}:{item['key']}")
    assert facts["from"] == "Sam Ortiz" and facts["from_address"] == "sam.ortiz@example.org"
    att = asyncio.run(__import__("inkbox_claude.gate.originals", fromlist=["x"]).read(spec.name, item))
    assert att["email"]["body"] == WORDS and att["email"]["from"] == [["Sam Ortiz", "sam.ortiz@example.org"]]
    offer = {**OFFER, "sources": [facts]}
    assert replydraft.suggests_reply(offer) and not replydraft.offer_on_mail(offer)
    assert askcard.offer_is_email(offer)


def test_every_source_whose_rows_name_a_person_in_parts_joins_the_name():
    for spec in list(feedspecs.SPECS) + [feedspecs.contact_spec("site", "site-admin", "site_list_contact_requests")]:
        if {"firstName", "lastName"} <= set(spec.detail_f):
            assert spec.name_f == ("firstName", "lastName") and spec.address_f, spec.name


# ---------------------------------------------------------------------------------------------
# (E) no path to him goes around the check
# ---------------------------------------------------------------------------------------------
#
# Every message to him is written out by manager._send (tests/test_loop_boundaries.py: no channel call outside the
# outbox drain and the listed exceptions, and no new exception can be added). So the guarantee is held by three facts,
# each checked here from the source: _send runs the reply rules before it writes the outbox row or sends; the card
# builders run the one check; and every listed exception that edits a message is one of the edits reviewed below,
# none of which lays out a new card that suggests a reply without the check. A new sender is caught by the ratchet
# before it can bypass any of this (test_a_new_unguarded_sender_is_found).

REVIEWED_EDITS = {
    "inkbox_claude/gate/askcard.py::rerender": "lays a card out again: through cardspec.checked",
    "inkbox_claude/gate/askcard.py::_tap": "More / Less on a card already sent (reply cards have no More)",
    "inkbox_claude/gate/askcard.py::_edit_tapped": "the card after his Edit tap: its words asked, no buttons",
    "inkbox_claude/gate/askcard.py::_tap_offer": "a card of several offers after a Yes (it never carries a reply)",
    "inkbox_claude/gate/askcard.py::settle": "a sent card's outcome line; its buttons go",
    "inkbox_claude/gate/manager.py::GateSessionManager._edit_owner_message": "a notice's update in place, no buttons",
    "inkbox_claude/gate/manager.py::GateSessionManager._send": "the one writer: runs cardspec.reply_gate",
    "inkbox_claude/gate/manager.py::GateSessionManager.send_schedule_notice": "a schedule's notice, no card",
    "inkbox_claude/gate/imsgbrief.py::_relabel": "the texts brief, not a suggestion",
    "inkbox_claude/gate/imsgbrief.py::tap": "the texts brief, not a suggestion",
    "inkbox_claude/gate/ledgerfiles.py::post": "a ledger file to a group",
    "inkbox_claude/gate/proofreview.py::_show": "a proof's buttons",
    "inkbox_claude/gate/replystyle.py::tap": "a reply's More / Less",
    "inkbox_claude/gate/settingcard.py::_replace": "a setting's card",
    "inkbox_claude/gate/stalebuttons.py::_push": "takes stale buttons off",
}


def _function(path, qualname):
    tree = ast.parse((ROOT / path).read_text())
    parts = qualname.split(".")
    nodes = tree.body
    for part in parts:
        node = next(n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and n.name == part)
        nodes = node.body
    return node


def _calls(node, name):
    return [n.lineno for n in ast.walk(node) if isinstance(n, ast.Call) and (
        getattr(n.func, "attr", None) == name or getattr(n.func, "id", None) == name)]


def test_every_message_to_him_passes_the_reply_gate_before_it_is_written_out():
    send = _function("inkbox_claude/gate/manager.py", "GateSessionManager._send")
    gate = _calls(send, "reply_gate")
    assert len(gate) == 1
    assert gate[0] < min(_calls(send, "add_outbox") + _calls(send, "send_fn"))
    public = _function("inkbox_claude/gate/manager.py", "GateSessionManager.send")
    assert _calls(public, "_send") and not _calls(public, "send_fn")


def test_the_card_builders_run_the_one_check():
    assert _calls(_function("inkbox_claude/gate/manager.py", "GateSessionManager.send_to_approver"), "checked")
    assert _calls(_function("inkbox_claude/gate/askcard.py", "rerender"), "checked")
    src = (ROOT / "inkbox_claude/gate/cardspec.py").read_text()
    checked = _function("inkbox_claude/gate/cardspec.py", "checked")
    assert _calls(checked, "reply_of") and _calls(checked, "refuse")
    assert "def reply_problems" in src and "reply=reply" in ast.unparse(checked)


def test_every_channel_exception_is_a_reviewed_edit_and_no_new_one_exists():
    baseline = json.loads((ROOT / "tests/fixtures/loop_allowlist.json").read_text())["channel"]
    edits = {k.split(" -> ")[0] for k in baseline if ".telegram." in k.split(" -> ")[1] or "send_fn" in k}
    gate_files = {k for k in edits if k.startswith("inkbox_claude/gate/")}
    assert gate_files <= set(REVIEWED_EDITS), sorted(gate_files - set(REVIEWED_EDITS))


def test_a_new_unguarded_sender_is_found():
    # A function that sent a card to him straight on Telegram, around the outbox and its gate, is a new channel
    # boundary: the ratchet (tests/test_loop_boundaries.py) fails on it, and it is in no reviewed list.
    scan = Inventory("inkbox_claude/gate/new_offers.py")
    scan.visit(ast.parse("from .. import telegram\n"
                         "async def offer_reply(chat, text, rows):\n"
                         "    await telegram.send_message(chat, text, buttons=rows)\n"))
    found = set(scan.rows["channel"])
    assert found and not {k.split(" -> ")[0] for k in found} & (SENDER | set(REVIEWED_EDITS))
    baseline = json.loads((ROOT / "tests/fixtures/loop_allowlist.json").read_text())["channel"]
    assert not found & set(baseline)
    from tests.test_loop_boundaries import unchanged
    with pytest.raises(AssertionError):
        unchanged({**{k: v for k, v in baseline.items()}, **{k: {"count": 1, "body": ""} for k in found}}, baseline)


def test_a_chat_ready_card_is_not_held_to_the_email_layout(manager):
    # Work done first for a chat message holds the exact message he would send: its card shows it as it will go, so
    # the reply rules (which need the email layout) do not apply to it, whatever the decision's kind.
    item = {"key": "tg-team:-1001:9", "title": "Rosa Vance: can you send me the venue address?",
            "messages": [{"sender": "Rosa Vance", "text": "can you send me the venue address?"}]}
    tid = manager.store.create_task("Prepared actions", [])["id"]
    req, _ = manager.store.create_prepared_request(
        source="telegram", item=item, task="Reply to Rosa with the venue address.", kind="reply",
        prompt="p", scopes=[], task_id=tid, limit=100,
        prepare_extra={"arrive": {"ref": "telegram:tg-team:-1001:9", "offer": {"kind": "reply"}, "direct": True}})
    manager.store.set_state(req.id, "pending", status={**manager.store.get_request(req.id).status,
                                                       "confirm": {"tool": "mcp__host__telegram_send",
                                                                   "args": {"chat": "-1001", "text": "It is 12 Pine St."}}})
    assert cardspec.reply_of(manager, manager.store.get_request(req.id)) is None
