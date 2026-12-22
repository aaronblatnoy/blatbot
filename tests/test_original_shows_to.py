"""The original on a card always says who or where it was sent to: a To line under From, above Date.

The owner, 2026-12-19, looking at a card that suggests a reply, whose original block read "Original message / From:
<name> <address> / Date: <when>" with nothing between: "Needs to be a 'To' under the from and above date."

So (gate/cardspec.py ORIGINAL_MUST, REPLY_RULES "no recipient" and "to line"):

* an email's original shows its own To header;
* a person's message from a source that is not a mailbox (a website contact form) shows where it was sent, by the
  source's own plain name as the instance configures it (feedspecs.place_name), put on the item at the source
  (feedspecs.SENT_TO) and derived again for an item stored before it carried one (originals.sent_to);
* a record that names no recipient is refused, never sent without the line or with a made-up one.

Invented people, addresses, forms and sources only; nothing is sent anywhere.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, cardspec, emailcard, feedspecs, originals, prepare, readycard, replydraft,
                                suggestions as sg)
from tests.test_prepare import manager  # noqa: F401
from tests.test_reply_needs_draft import _world  # noqa: F401 - the reply tests' settings hold here too
from tests.test_reply_needs_draft import (FORM, ITEM, OFFER, SEND_REPLY, SOURCE, WHEN, WORDS, _contact_request,
                                          _good_card, _hold, _real, _reply_facts)

FORM_SPEC = feedspecs.contact_spec("site", "site-admin", "site_list_contact_requests", FORM)


def _lines(text):
    return [ln for ln in telegram.visible(text).split("\n") if ln.strip()]


def _registered(monkeypatch, spec=FORM_SPEC):
    """The instance's configured contact form, as the feed registry has it."""
    real = feedspecs.by_name
    monkeypatch.setattr(feedspecs, "by_name", lambda: {**real(), spec.name: spec})


def _unregistered(monkeypatch):
    """No contact form configured for the source: nothing names where its messages were sent."""
    real = feedspecs.by_name
    monkeypatch.setattr(feedspecs, "by_name", lambda: {k: v for k, v in real().items() if k != SOURCE})


def _email_card(original, label=cardspec.ORIGINAL):
    data = {"kind": "email ready", "rid": 7, "header": "Reply to Dana Reyes about the venue is ready",
            "source": "Dana Reyes · email · Fri 12/18 3:18 PM", "original": original, "original_label": label,
            "response": replydraft.as_message({"to": ["Dana Reyes <dana@example.org>"], "cc": [],
                                               "subject": "Re: Venue", "body": "Hi Dana,\n\nThursday works.\n\nBest,"}),
            "steps": ["Read Dana's email", "Wrote the reply below"], "notes": [],
            "writes": [{"label": "Send", "data": "ask:7:send"}, {"label": "Draft", "data": "ask:7:draft"}]}
    return cardspec.email_card(data, "telegram")


# ---------------------------------------------------------------------------------------------
# where To comes from
# ---------------------------------------------------------------------------------------------

def test_an_emails_original_shows_from_then_to_then_date():
    msg = emailcard.message(frm="Dana Reyes <dana@example.org>", to="Alex Kim <alex@example.com>", date=WHEN,
                            subject="Venue", body="Hi Alex,\n\nIs Thursday still good for the venue?\n\nDana")
    text, buttons = _email_card(msg)
    lines = _lines(text)
    at = lines.index(cardspec.ORIGINAL)
    assert lines[at + 1] == "From: Dana Reyes <dana@example.org>"
    assert lines[at + 2] == "To: Alex Kim <alex@example.com>"
    assert lines[at + 3].startswith("Date: ") and lines[at + 4] == "Subject: Venue"
    assert cardspec.validate("email ready", text, buttons) == []


def test_a_cc_stands_between_to_and_date():
    msg = emailcard.message(frm="Dana Reyes <dana@example.org>", to="Alex Kim <alex@example.com>",
                            cc="Lee Park <lee@example.net>", date=WHEN, subject="Venue", body="Is Thursday good?")
    text, buttons = _email_card(msg)
    lines = _lines(text)
    at = lines.index(cardspec.ORIGINAL)
    assert [ln.split(":", 1)[0] for ln in lines[at + 1:at + 6]] == ["From", "To", "Cc", "Date", "Subject"]
    assert cardspec.validate("email ready", text, buttons) == []
    reply = {**_reply_facts(), "label": cardspec.ORIGINAL, "from": "Dana Reyes", "to": "Alex Kim",
             "original": "Is Thursday good?"}
    assert not [p for p in cardspec.reply_problems("email ready", text, reply)
                if p in (cardspec.REPLY_RULES["to line"], cardspec.REPLY_RULES["no recipient"])]


def test_a_contact_form_message_carries_where_it_was_sent_from_the_source():
    raw = json.dumps({"data": [{"id": "c-1", "firstName": "Sam", "lastName": "Ortiz", "email": "sam.ortiz@example.org",
                                "message": WORDS, "createdAt": WHEN}]})
    item = feedspecs.items_from(FORM_SPEC, raw, time.time())[0]
    assert item[feedspecs.SENT_TO] == FORM                              # the form's own name, as the instance gives it
    unnamed = feedspecs.contact_spec("site", "site-admin", "site_list_contact_requests")
    named = feedspecs.items_from(unnamed, raw, time.time())[0][feedspecs.SENT_TO]
    assert named and named == feedspecs.place_name(unnamed)              # else the name its connection goes by
    # A source whose items are not messages sent to it carries none.
    assert not any(feedspecs.place_name(s) for s in feedspecs.SPECS if not s.to_place)
    msg = originals.with_recipient(originals.person_original(item)["email"], FORM_SPEC.name, item)
    assert emailcard.people(msg["to"]) == FORM
    assert originals.person_original(item)["email"]["to"] == []         # the reply's From is never the form


def test_a_contact_form_card_shows_the_forms_name_as_to(manager, monkeypatch):
    async def check(source, p, held):
        return {"ok": True, "why": "the reply answers the message"}
    monkeypatch.setattr(prepare, "check", check)
    req = _hold(manager, _contact_request(manager), SEND_REPLY)
    asyncio.run(prepare.finish(manager, req, {"ok": True}))
    fresh = manager.store.get_request(req.id)
    shown, markup, _o, _ = askcard.render_card("", req.id, "telegram", req=fresh, manager=manager)
    lines = _lines(shown)
    at = lines.index(cardspec.ORIGINAL_MESSAGE)
    assert lines[at + 1] == "From: Sam Ortiz <sam.ortiz@example.org>"
    assert lines[at + 2] == f"To: {FORM}" and lines[at + 3].startswith("Date: ")
    reply = cardspec.reply_of(manager, fresh)
    assert reply["to"] == FORM and cardspec.reply_problems(cardspec.kind_of(fresh), shown, reply) == []
    # The reply still goes out from its own account, never from the form's name.
    draft = lines[lines.index(cardspec.REPLY_HEADING) + 1]
    assert draft.startswith("From: ") and FORM not in draft


# ---------------------------------------------------------------------------------------------
# a card whose original has no To is refused
# ---------------------------------------------------------------------------------------------

def test_an_original_with_no_to_line_breaks_the_card_check_and_the_reply_rule():
    bare = emailcard.message(frm="Sam Ortiz <sam.ortiz@example.org>", date=WHEN, body=WORDS)
    text, buttons = _good_card(original=bare)
    broken = cardspec.validate("email offer", text, buttons, [])
    assert f"no 'To' line in the {cardspec.ORIGINAL_MESSAGE!r} block" in broken
    assert cardspec.REPLY_RULES["to line"] in cardspec.reply_problems("email offer", text, _reply_facts())
    # The same under the other heading, on every kind of card that shows an original.
    mail, mail_buttons = _email_card(emailcard.message(frm="Dana Reyes <dana@example.org>", date=WHEN, body="Hi"))
    for kind in ("email ready", "email draft", "email result", "email settled"):
        assert f"no 'To' line in the {cardspec.ORIGINAL!r} block" in cardspec.validate(kind, mail, mail_buttons)
    assert all("To" in s["must"] and "From" in s["must"] for k in cardspec.EMAIL_KINDS
               for s in cardspec.SPECS[k]["sections"] if s["name"] == "original")


def test_a_to_line_out_of_its_place_breaks_the_reply_rule():
    lines = telegram.visible(_good_card()[0]).split("\n")
    lines.remove(f"To: {FORM}")
    date = next(i for i, ln in enumerate(lines) if ln.startswith("Date:"))
    lines.insert(date + 1, f"To: {FORM}")                                # under Date, not under From
    assert cardspec.REPLY_RULES["to line"] in cardspec.reply_problems("email offer", "\n".join(lines),
                                                                      _reply_facts())


def test_a_record_that_names_no_recipient_is_refused_and_he_gets_the_plain_notice(tmp_path, monkeypatch):
    # An item from a source that names no place and carries none (no configured form, no account of his).
    _unregistered(monkeypatch)
    item = {k: v for k, v in ITEM.items() if k != feedspecs.SENT_TO}
    assert originals.sent_to(SOURCE, item) == ""
    assert cardspec.REPLY_RULES["no recipient"] in cardspec.reply_problems(
        "email offer", _good_card()[0], _reply_facts(to=""))
    m, channel = _real(tmp_path, monkeypatch)
    req = sg._record(m.store, "test", sg.structured(dict(OFFER)), sg._shared_task(m.store))
    assert cardspec.reply_of(m, m.store.get_request(req.id))["to"] == ""
    asyncio.run(m.send_to_approver(sg.message_for(req.id, OFFER["text"]), kind="proactive", ask=req.id,
                                   topic="suggestions", channel="telegram"))
    assert [c for c in channel.sent if c[3].get("ask_request_id")] == []       # no card for it
    assert m.store.get_request(req.id).state == "failed"                      # its suggestion is closed
    assert len(channel.sent) == 1                                              # the plain notice, once
    notice = telegram.visible(channel.sent[0][1])
    assert "could not be drafted" in notice and "who or where it was sent to" in notice


def test_the_same_offer_goes_out_with_its_forms_name_when_the_instance_names_the_form(tmp_path, monkeypatch):
    _unregistered(monkeypatch)
    _registered(monkeypatch)
    m, channel = _real(tmp_path, monkeypatch)
    req = sg._record(m.store, "test", sg.structured(dict(OFFER)), sg._shared_task(m.store))
    assert cardspec.reply_of(m, m.store.get_request(req.id))["to"] == FORM
    asyncio.run(m.send_to_approver(sg.message_for(req.id, OFFER["text"]), kind="proactive", ask=req.id,
                                   topic="suggestions", channel="telegram"))
    cards = [c for c in channel.sent if c[3].get("ask_request_id") == req.id]
    assert len(cards) == 1
    lines = _lines(cards[0][1])
    at = lines.index(cardspec.ORIGINAL_MESSAGE)
    assert lines[at + 1].startswith("From: Sam Ortiz") and lines[at + 2] == f"To: {FORM}"


# ---------------------------------------------------------------------------------------------
# a card stored before this change
# ---------------------------------------------------------------------------------------------

def _old_card(manager, monkeypatch, item):
    """A pending card about a contact-form message, made before its item carried where it was sent, and its text as
    it was laid out then (no To line)."""
    async def check(source, p, held):
        return {"ok": True, "why": "the reply answers the message"}
    monkeypatch.setattr(prepare, "check", check)
    req = _contact_request(manager)
    p = dict(manager.store.get_request(req.id).status["prepare"])
    p["item"] = dict(item)
    manager.store.put_status(req.id, "prepare", p)
    req = _hold(manager, manager.store.get_request(req.id), SEND_REPLY)
    asyncio.run(prepare.finish(manager, req, {"ok": True}))
    fresh = manager.store.get_request(req.id)
    data = readycard.email_data(fresh, manager=manager)
    data["original"] = {k: v for k, v in (data.get("original") or {}).items() if k != "to"}
    text, markup = cardspec.email_card(data, "telegram", req=fresh)
    assert not [ln for ln in _lines(text) if ln.startswith("To: ") and FORM in ln]
    return fresh, text, markup


def test_a_card_stored_before_the_change_lays_out_again_with_its_to(manager, monkeypatch):
    _unregistered(monkeypatch)
    _registered(monkeypatch)
    item = {k: v for k, v in ITEM.items() if k != feedspecs.SENT_TO}
    fresh, old, markup = _old_card(manager, monkeypatch, item)
    text, buttons, _files = cardspec.checked(manager, fresh, old, markup, None)   # as askcard.rerender does
    lines = _lines(text)
    at = lines.index(cardspec.ORIGINAL_MESSAGE)
    assert lines[at + 2] == f"To: {FORM}" and lines[at + 3].startswith("Date: ")
    assert buttons and [b["text"] for row in buttons for b in row][0] == "Send"


def test_a_stored_card_whose_recipient_cannot_be_derived_takes_the_refusal_path(manager, monkeypatch):
    _unregistered(monkeypatch)
    item = {k: v for k, v in ITEM.items() if k != feedspecs.SENT_TO}
    fresh, old, markup = _old_card(manager, monkeypatch, item)
    with pytest.raises(cardspec.ReplyRefused) as got:
        cardspec.checked(manager, fresh, old, markup, None)
    assert cardspec.REPLY_RULES["no recipient"] in got.value.problems


def test_an_email_with_no_to_header_is_shown_to_the_account_that_received_it(monkeypatch):
    monkeypatch.setattr(prepare, "account_for", lambda item: ("google", "owner@example.com"))
    msg = emailcard.message(frm="Dana Reyes <dana@example.org>", date=WHEN, body="Hi")
    shown = originals.with_recipient(msg, "mail", {"key": "google:m-1"})
    assert emailcard.people(shown["to"]) == "owner@example.com"
    kept = emailcard.message(frm="Dana Reyes <dana@example.org>", to="Lee Park <lee@example.net>", body="Hi")
    assert originals.with_recipient(kept, "mail", {"key": "google:m-1"}) is kept    # its own To, untouched



# -- a chat message: sent to him (a direct chat) or to the group it was said in ------------------------------------
# The owner, 2026-12-21, shown a notice that a reply to a teammate's direct message "could not be drafted: its card
# broke a rule: the original does not say who or where it was sent to, and its record names no one". A chat message's
# item names its chat (the first line of its detail, put there at the source); nothing read it.

def _chat_source(monkeypatch, name="team_chat"):
    monkeypatch.setattr(prepare, "CHAT_SOURCES", (name, "telegram"))
    return name


def test_a_direct_chat_message_was_sent_to_him(monkeypatch):
    source = _chat_source(monkeypatch)
    monkeypatch.setattr(originals, "_owner_name", lambda: "Lee Park")
    item = {"key": "5550001:31", "title": "Dana Reyes: Can you answer Sam's email", "detail": "Dana Reyes", "when": WHEN}
    assert originals.sent_to(source, item) == "Lee Park"
    assert originals.sent_to(source, {**item, "detail": ""}) == "Lee Park"      # a chat with no title is a direct one


def test_a_group_chat_message_was_sent_to_its_group(monkeypatch):
    source = _chat_source(monkeypatch)
    monkeypatch.setattr(originals, "_owner_name", lambda: "Lee Park")
    item = {"key": "-100777:9", "title": "Dana Reyes: Who has the venue list", "when": WHEN,
            "detail": "Venue team\nSam Ortiz: I sent it Friday"}
    assert originals.sent_to(source, item) == "Venue team"
    assert originals.sent_to("telegram", item) == "Venue team"


def test_a_chat_message_with_no_owner_name_and_no_group_names_no_one(monkeypatch):
    source = _chat_source(monkeypatch)
    monkeypatch.setattr(originals, "_owner_name", lambda: "")
    assert originals.sent_to(source, {"key": "5550001:31", "title": "Dana Reyes: Hi", "detail": "Dana Reyes"}) == ""


def test_a_chat_messages_original_gets_its_to(monkeypatch):
    source = _chat_source(monkeypatch)
    monkeypatch.setattr(originals, "_owner_name", lambda: "Lee Park")
    item = {"key": "5550001:31", "title": "Dana Reyes: Can you answer Sam's email", "detail": "Dana Reyes", "when": WHEN}
    msg = emailcard.message(frm="Dana Reyes", date=WHEN, body="Can you answer Sam's email")
    assert emailcard.people(originals.with_recipient(msg, source, item)["to"]) == "Lee Park"
