"""Reply all is the default of an email reply Blatbot writes (gate/replydraft.py reply_all, gate/mailheaders.py
thread_reply_all).

The owner, 2026-12-21: "default should be reply all." A reply to an email goes to everyone on it: the sender in To,
everyone else it was sent or copied to in Cc, never his own addresses, unless his own words ask for fewer. Code
completes the first draft; once his words change it nothing is added back; a reply call on a thread that names no one
is reply all, as its card says; a call that names its own recipients is never switched to reply all (its card shows
exactly who gets it). Made-up people and example addresses only; nothing is sent and no draft is saved."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, originals, prepare, readycard, referent, replydraft, sendpress, signature,
                                suggestions as sg)
from tests.arrive_shape import Model, answer
from tests.test_arrive import _manager, _world  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_reply_draft import (EMAIL_BODY, KEY, MAIL, OFFER, READS, RESPONSE, SEND, DRAFT, SERVER,
                                    _work_first, incident_decision, mailbox, prepared_request, run, sent_cards)  # noqa: F401

OWNER = "sam@example.org"
LEE = "Lee Park <lee@example.org>"
PAT = "Pat Moss <pat@example.org>"


def original_email(**over):
    """The original as code reads it (originals.read): from Dana, to him and Lee, copied to Pat."""
    row = {"from": "Dana Reyes <dana@example.org>", "to": f"Sam Lee <{OWNER}>, {LEE}", "cc": PAT,
           "date": "Thu, 17 Dec 2026 10:05:00 -0500", "subject": MAIL["title"], "body": EMAIL_BODY}
    row.update(over)
    return originals.email_original(originals.email_of(row), [], title=MAIL["title"], when=MAIL["when"])


@pytest.fixture(autouse=True)
def _everyone(_work_first, monkeypatch):
    """The original has more people on it than the sender; his own address is known to the code."""
    async def read(source, item, **kw):
        return original_email()
    monkeypatch.setattr(originals, "read", read)
    monkeypatch.setattr(originals, "owner_addresses", lambda store=None: {OWNER})
    monkeypatch.setattr(prepare, "account_for", lambda item: (SERVER, OWNER)
                        if str((item or {}).get("key") or "").startswith(f"{SERVER}:") else ("", ""))


# ---------------------------------------------------------------------------------------------
# the rule itself
# ---------------------------------------------------------------------------------------------

def test_everyone_on_the_email_is_added_to_cc_but_never_him_and_never_twice():
    got = replydraft.reply_all(RESPONSE, original_email(), {OWNER})
    assert got["to"] == ["Dana Reyes <dana@example.org>"]
    assert got["cc"] == [LEE, PAT]
    assert got["subject"] == RESPONSE["subject"] and got["body"] == RESPONSE["body"]
    # Already there (by address, or by name when the response names them alone): not added again.
    named = {**RESPONSE, "to": ["Dana Reyes"], "cc": ["lee@example.org"]}
    assert replydraft.reply_all(named, original_email(), {OWNER})["cc"] == ["lee@example.org", PAT]
    # The account the reply goes out from is never added either.
    assert replydraft.reply_all(RESPONSE, original_email(), {"other@example.net"}, also=[OWNER])["cc"] == [LEE, PAT]
    # His addresses not known (only the account): nobody is added, whoever else might be him.
    assert replydraft.reply_all(RESPONSE, original_email(), set(), also=[OWNER]) == RESPONSE


def test_nothing_is_added_when_his_addresses_or_the_original_are_not_known():
    assert replydraft.reply_all(RESPONSE, original_email(), set()) == RESPONSE          # nobody who might be him
    assert replydraft.reply_all(RESPONSE, originals.missing("email", "not read"), {OWNER}) == RESPONSE
    assert replydraft.reply_all(RESPONSE, None, {OWNER}) == RESPONSE
    assert replydraft.reply_all({"to": []}, original_email(), {OWNER}) == {"to": []}   # not a response: as it was


def test_what_the_model_is_told_says_reply_all_unless_he_asked_for_fewer():
    for text in (replydraft.GUIDE, replydraft.DIRECT_SYSTEM):
        assert "everyone" in text and "fewer" in text and "usually the sender" not in text
    assert "fewer" in replydraft.prompt_line({replydraft.ITEM_KEY: RESPONSE})


# ---------------------------------------------------------------------------------------------
# (1) the first draft is completed by code
# ---------------------------------------------------------------------------------------------

def test_a_new_offers_response_is_reply_all_and_its_card_shows_everyone(monkeypatch):
    offer = sg.structured({**OFFER, "from_items": [{"source": "mail", "item": dict(MAIL)}],
                           "sources": [{"source": "mail", "from": "Dana Reyes", "subject": MAIL["title"],
                                        "says": "Could you confirm?"}]})
    asyncio.run(sg.with_attachments(SimpleNamespace(store=None), offer))
    assert offer["response"]["cc"] == [LEE, PAT]
    rec = sg.offer_record(offer)
    assert rec["response"]["cc"] == [LEE, PAT]
    draft = next(a for a in rec["attachments"] if a.get("kind") == "draft")
    assert draft["email"]["cc"] == [["Lee Park", "lee@example.org"], ["Pat Moss", "pat@example.org"]]
    text = telegram.visible(askcard.suggestion_card(rec, 41, "telegram")[0])
    assert f"Cc: {LEE}, {PAT}" in text
    assert OWNER not in text.split("I would reply", 1)[1]                 # never his own address on the reply


def test_the_response_a_prepared_reply_starts_from_is_reply_all(tmp_path, monkeypatch):
    m, _channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    kept = req.status["prepare"]["item"][replydraft.ITEM_KEY]
    assert kept["to"] == RESPONSE["to"] and kept["cc"] == [LEE, PAT]
    assert "lee@example.org" in req.prompt and "unless his words ask for fewer" in req.prompt


def test_a_draft_cards_direct_draft_is_reply_all_and_its_send_names_exactly_those_people(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    p = dict(req.status["prepare"])
    p["item"] = {k: v for k, v in p["item"].items() if k != replydraft.ITEM_KEY}       # nothing drafted so far
    m.store.put_status(req.id, "prepare", p)

    async def drafted(email, **kw):
        return replydraft.clean(RESPONSE)
    monkeypatch.setattr(replydraft, "drafted", drafted)
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": False, "error": "timed out"}))
    fresh = m.store.get_request(req.id)
    assert readycard.draft_card(fresh)
    assert readycard.card_response(fresh)["cc"] == [LEE, PAT]
    # (5) The call a tap carries out names exactly the people the card shows, and is never switched to reply all.
    held = fresh.status["confirm"]
    assert held["tool"] == SEND and held["args"]["cc"] == f"{LEE}, {PAT}" and "reply_all" not in held["args"]
    assert "reply_all" not in signature.apply(SEND, held["args"])
    text = telegram.visible(sent_cards(channel)[-1][1])
    assert f"Cc: {LEE}, {PAT}" in text


# ---------------------------------------------------------------------------------------------
# (2) his words win: nothing is added back
# ---------------------------------------------------------------------------------------------

def test_after_his_edit_drops_someone_nobody_is_added_back_to_an_offer(monkeypatch):
    offer = sg.structured({**OFFER, "from_items": [{"source": "mail", "item": dict(MAIL)}],
                           "sources": [{"source": "mail", "from": "Dana Reyes", "subject": MAIL["title"],
                                        "says": "Could you confirm?"}]})
    asyncio.run(sg.with_attachments(SimpleNamespace(store=None), offer))
    assert offer["response"]["cc"] == [LEE, PAT]                  # the first draft: reply all
    narrowed = {**offer["response"], "cc": [PAT]}

    async def direct(email, **kw):
        assert kw.get("change") == "leave Lee off this one"
        return replydraft.clean(narrowed)
    monkeypatch.setattr(replydraft, "direct", direct)
    asyncio.run(sg._redraft(offer, "leave Lee off this one", 41))
    assert offer["response"]["cc"] == [PAT]                       # his words: Lee stays off
    draft = next(a for a in offer["attachments"] if a.get("kind") == "draft")
    assert draft["email"]["cc"] == [["Pat Moss", "pat@example.org"]]


def test_after_his_edit_drops_someone_the_prepared_reply_is_not_completed_again(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    assert req.status["prepare"]["item"][replydraft.ITEM_KEY]["cc"] == [LEE, PAT]      # the first draft
    # His edit's run narrowed it to Dana alone, and that run then ended with no write: the card keeps his version.
    only_dana = {**RESPONSE, "cc": []}
    p = dict(req.status["prepare"])
    p["item"] = {**p["item"], replydraft.ITEM_KEY: only_dana}
    m.store.put_status(req.id, "prepare", p)
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": False, "error": "timed out"}))
    fresh = m.store.get_request(req.id)
    assert readycard.draft_card(fresh)
    assert readycard.card_response(fresh)["cc"] == []
    assert "Cc:" not in telegram.visible(sent_cards(channel)[-1][1]).split("I would reply", 1)[1]


# ---------------------------------------------------------------------------------------------
# (4) a reply call on a thread that names no one is reply all, as its card says
# (5) a call that names its own recipients is never switched to reply all
# ---------------------------------------------------------------------------------------------

THREAD_REPLY = {"user_google_email": OWNER, "thread_id": "thread-harbor-1", "subject": RESPONSE["subject"],
                "body": RESPONSE["body"]}


def test_a_held_thread_reply_naming_no_one_goes_out_as_reply_all_as_its_card_says(tmp_path, monkeypatch):
    m, _channel = _manager(tmp_path, monkeypatch)
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    run(m, Model(answer([incident_decision()])))
    req = prepared_request(m)
    m.store.set_state(req.id, "running")
    assert check(m, req, SEND, dict(THREAD_REPLY), allowed=set(READS + [SEND, DRAFT]))[0] == "deny"   # held
    held = prepare.holds_of(m.store.get_request(req.id).status["prepare"])[0]
    people = askcard.email_people(m.store.get_request(req.id), held["args"], "send_gmail_message", threaded=True)
    assert people["recipients"] == "reply all"                    # what the card says
    # What is carried out (every performed mail call, and the press's fingerprint, pass signature.apply) is that.
    assert signature.apply(SEND, held["args"])["reply_all"] is True
    assert '"reply_all":true' in sendpress.canonical(SEND, held["args"])
    # Saved as a draft instead, the draft is reply all too.
    tool, args, why = referent.draft_call(SEND, held["args"])
    assert (tool, why) == (DRAFT, "") and args["reply_all"] is True
    assert signature.apply(DRAFT, dict(THREAD_REPLY))["reply_all"] is True


@pytest.mark.parametrize("named", [{"to": "dana@example.org"}, {"cc": "pat@example.org"}, {"bcc": "pat@example.org"}])
def test_a_call_that_names_its_own_recipients_is_never_switched_to_reply_all(named):
    args = {**THREAD_REPLY, **named}
    assert "reply_all" not in signature.apply(SEND, args)
    assert "reply_all" not in signature.apply(DRAFT, args)


def test_a_new_email_or_a_forward_is_never_reply_all():
    assert "reply_all" not in signature.apply(SEND, {k: v for k, v in THREAD_REPLY.items() if k != "thread_id"})
    assert "reply_all" not in signature.apply(SEND, {**THREAD_REPLY, "forward_message_id": "m-1"})
    assert "reply_all" not in signature.apply("mcp__other-mail__send_email", dict(THREAD_REPLY))
