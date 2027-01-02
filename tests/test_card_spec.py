"""A card about an email, defined once (gate/cardspec.py): one builder from structured data, one check at the one
place cards are sent, both emails labelled, no quoted block, no text file, and its suggested writes always on it.

The owner, 2026-12-18, about a card for an email that asked him for work (it had two unlabelled blue quoted blocks,
only Edit and Skip, and two text files under it): "these txt files are useless, stop sending them", "what happened
to the suggested writes? that's a must ahve", "what happened to formatting these nicely and labelling what's a
draft, what's the original email", "i really don't get why it's so hard for you to format these nicely and have a
deterministic enforcement mechamism for this", and "i don't like these blue things in general btw".

The incident below is rebuilt with made-up people, mailboxes and sites; nothing is read from a real connection and
nothing is sent anywhere."""
from __future__ import annotations

import ast
import asyncio
import json
import logging
from pathlib import Path

import pytest

from inkbox_claude import telegram, tgformat
from inkbox_claude.gate import (arrive, askcard, cardrules, cardspec, emailcard, originals, prepare, readycard, referent, replydraft,
                                settings, suggestions as sg)
from inkbox_claude.gate import ownergate, scopes as scopes_mod
import source_scan
from tests.arrive_shape import Model, answer, decision
from tests.test_arrive import _manager, _recorded, _world  # noqa: F401
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_prepare import check, manager  # noqa: F401
from tests.test_ready_card import _work_first  # noqa: F401
from tests.test_referent import owner  # noqa: F401

B0, B1 = telegram.BOLD
SERVER = "example-google"
ACCOUNT = "rowing@example.net"
SEND = f"mcp__{SERVER}__send_gmail_message"
DRAFT = f"mcp__{SERVER}__draft_gmail_message"
READS = [f"mcp__{SERVER}__search_gmail_messages", f"mcp__{SERVER}__get_gmail_message_content",
         f"mcp__{SERVER}__get_gmail_thread_content"]
SITE = "mcp__example-site__change_member_title"
SITE_ARGS = {"member": "Riley Park", "new_title": "Commodore"}
WORK_LABEL = "Change member title"     # the write's own label (writekinds.button_label from the held call)
KEY = f"{SERVER}:msg-title-1"
ASK = ("Hi, this is Riley. Can you please change Riley's title on the club website from captain to commodore.\n\n"
       "Thanks,\nRiley")
ROW = {"id": "msg-title-1", "from": "Riley Park <riley@example.net>", "to": "Lakeside Rowing <rowing@example.net>",
       "date": "Fri, 18 Dec 2026 17:21:00 -0500", "subject": "Club", "body": ASK}
ITEM = {"key": KEY, "title": "Club", "detail": "Riley Park <riley@example.net>", "gist": ASK,
        "when": "2026-12-18T22:21:00+00:00", "thread": "thread-title-1"}
DOING = ("Hi Riley,\n\nThanks for the note. Your title on the club website is being changed from Captain to "
         "Commodore with this reply.\n\nBest,\nAlex")
LOOKING = ("Hi Riley,\n\nThanks for the note. I will look into the title on the club website and get back to you."
           "\n\nBest,\nAlex")
PROMISING = ("Hi Riley,\n\nGot it. Your title on the club website will change from Captain to Commodore once the "
             "edit is approved.\n\nBest,\nAlex")
RESPONSE = {"to": ["Riley Park <riley@example.net>"], "cc": [], "subject": "Re: Club", "body": DOING}
HELD = {"user_google_email": ACCOUNT, "thread_id": "thread-title-1", "to": "Riley Park <riley@example.net>",
        "subject": "Re: Club", "body": DOING}
READY = {"header": "Riley Park's title change on the club site is ready",
         "source": "Riley Park · email · 5:21 PM",
         "plan": ["Read Riley Park's email", "Prepared the title change on the club site", "Wrote the reply below"],
         "options": ["send", "draft"]}


def original():
    return originals.stored([originals.email_original(originals.email_of(ROW), [], title="Club",
                                                       when=ITEM["when"])], "spec-original")[0]


def mailbox(monkeypatch, tools):
    monkeypatch.setitem(scopes_mod.SCOPES, "test_club_mail", {"tools": list(tools)})
    monkeypatch.setattr(prepare, "scopes_for", lambda source, item: ["test_club_mail"])
    monkeypatch.setattr(prepare, "account_for", lambda item: (SERVER, ACCOUNT)
                        if str((item or {}).get("key") or "").startswith(f"{SERVER}:") else ("", ""))


_KEYS = iter(range(1, 1000))


def prepared(m, *, action="Change Riley Park's title on the club website from Captain to Commodore", response=None,
             work_not_done=""):
    """The email's work prepared first, as arrive.handle starts it: the mark, the original read by code, the work the
    email asks for (`action`) or why it is not done here (`work_not_done`)."""
    item = {**ITEM, "key": f"{KEY}-{next(_KEYS)}", replydraft.ITEM_KEY: dict(response or RESPONSE)}
    if work_not_done:
        item[replydraft.WORK_KEY] = work_not_done
    rows = sg._rows(m.store, "SELECT id FROM tasks WHERE title=?", ("Prepared actions",))
    tid = rows[0]["id"] if rows else m.store.create_task("Prepared actions", [])["id"]
    extra = {"arrive": {"ref": f"mail:{item['key']}", "offer": {}, "direct": True,
                        "origin": {"kind": "timer", "timer_id": 7, "source": "mail"}},
             "original": original()}
    if action:
        extra.update(action=action, action_repo=False)
    req, _ = m.store.create_prepared_request(
        source="mail", item=item, task="Reply to Riley Park.", kind="reply",
        prompt=prepare.prompt_for("mail", item, "Reply to Riley Park.", kind="reply", ready=True, action=action),
        scopes=prepare.standing_scopes(), task_id=tid, limit=100, prepare_extra=extra)
    m.store.set_state(req.id, "running")
    return req


def finish(m, req):
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    return m.store.get_request(req.id)


def card(m, req, where="telegram"):
    text, markup, _full, follow = askcard.render_card("", req.id, where, req=m.store.get_request(req.id), manager=m)
    return text, markup


def labels(markup):
    return [b["text"] for row in markup or [] for b in row]


def no_quotes(text):
    raw = str(text or "")
    return not any(c in raw for c in (telegram.QUOTE_START, telegram.QUOTE_END) + telegram.BLOCK) and \
        "<blockquote" not in telegram.to_html(raw)


# ---------------------------------------------------------------------------------------------
# the incident, as a regression
# ---------------------------------------------------------------------------------------------

def test_a_kind_he_waved_off_never_changes_what_a_card_he_gets_contains(manager, monkeypatch):
    # prepare.avoided: reply work from mail was left three times lately. The row stays work, prepared as if nothing had
    # been waved off; the rule only decides whether a card goes (arrive.screen), and a direct ask always gets one.
    monkeypatch.setattr(prepare, "avoided", lambda store: {("mail", "reply")})
    caps = {"file_worker": True, "agent": True, "repo_agent": False, "assignment": False, "discussion": False}
    context = {"work_capabilities": caps, "active_goals": []}
    rows = prepare.rows_from(manager, "mail", [ITEM], [{"key": KEY, "verdict": "act", "kind": "reply",
                                                        "task": "Reply to Riley", "action": "Change the title"}],
                             context)
    assert rows[0]["verdict"] == "act" and rows[0]["action"] == "Change the title"
    assert rows[0]["waved_off"] == "he waved off reply work from mail lately" and "not_act" not in rows[0]
    direct = {"decision": {"verdict": rows[0], "item": ITEM, "direct": True}, "offer": None, "prepared": True}
    other = {"decision": {"verdict": dict(rows[0]), "item": {**ITEM, "key": f"{SERVER}:msg-2"}, "direct": False},
             "offer": None, "prepared": True}
    kept, dropped = arrive.screen(manager.store, "mail", [direct, other], 0.0)
    assert kept == [direct]
    assert [why for _, why in dropped] == ["he waved off reply work from mail lately"]


def test_the_incident_email_with_the_wave_off_rule_on_is_prepared_not_a_draft_card(tmp_path, monkeypatch):
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "1")
    settings.invalidate()
    monkeypatch.setattr(prepare, "avoided", lambda store: {("mail", "reply")})
    monkeypatch.setattr(prepare, "work_capabilities", lambda systems=None: {
        "file_worker": True, "agent": True, "repo_agent": False, "assignment": False, "discussion": False})
    mail = {"key": "work-mail-server:m-title", "title": "Club", "when": "Fri, 18 Dec 2026 17:21:00 -0500",
            "detail": "Riley Park <riley@example.net>"}
    offer = {"rests_on": [f"mail:{mail['key']}"], "from": "Riley Park", "asked": "Change the title on the website.",
             "thing": "request", "kind": "reply", "title": "Change Riley Park's title on the club site",
             "would_do": "Riley asked for a title change on the club website.",
             "task": "Change Riley Park's title on the club website and reply.", "why_now": "Riley asked today",
             "needs": "yes", "deadline": "", "more": "", "response": dict(RESPONSE, body=LOOKING)}
    model = Model(answer([decision(mail["key"], "card", prepare=True, offer=offer, todo="owner", direct=True,
                                   kind="reply", task="Reply to Riley Park and change the title",
                                   action="Change Riley Park's title on the club website to Commodore")]))

    async def body(source, item):
        return ASK
    asyncio.run(arrive.handle(m, "mail", [mail], model=model, content=body,
                              origin={"kind": "timer", "timer_id": 7, "source": "mail"}))
    rows = sg._rows(m.store, "SELECT request_id FROM prepared_actions")
    assert len(rows) == 1                                   # prepared, as if nothing had been waved off
    req = m.store.get_request(rows[0]["request_id"])
    assert req.status["prepare"]["action"].startswith("Change Riley Park's title")
    assert not readycard.draft_card(req)                    # never the draft card with no write
    assert [c for c in channel.sent if c[3].get("ask_request_id")] == []
    rec = _recorded(m)[sg.item_key("mail", mail)]
    assert rec["outcome"] == "prepared" and "not_prepared_first" not in rec["decision"]


def test_the_incident_gives_the_reply_and_the_work_a_card_each(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m)
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    assert m.store.note_prepared_why(req.id, "The title change Riley asked for.", ready=READY)
    assert check(m, req, SITE, dict(SITE_ARGS))[0] == "deny"
    req = finish(m, req)
    assert req.state == "pending" and m.send_to_approver.await_count == 2      # one card for each task
    child = work_of(m, req)
    assert child.state == "pending" and child.status["confirm"]["tool"] == SITE
    text, markup = card(m, req)
    shown = telegram.visible(text)
    # Labelled, in the one order, no quoted block, no paperclip line, no file.
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    lines = shown.split("\n")
    assert lines[0].startswith("Suggested task: Reply to Riley Park") and not cardrules.header_problem(lines[0])
    assert lines[2] == "↩ Riley Park · email · 5:21 PM"
    assert [(h, r) for h, _l, r in cardspec.blocks_of(text)] == [("I would reply", True)]
    o, d = lines.index(cardspec.ORIGINAL), cardspec._response_heading(lines)
    assert o < d and lines[o + 1].startswith("From: Riley Park") and lines[d + 1] == f"From: {ACCOUNT}"
    assert f"{B0}{cardspec.ORIGINAL}{B1}" in text and f"{B0}{cardspec.REPLY_HEADING}{B1}" in text
    assert "Sent:" not in shown and "📎" not in shown and no_quotes(text)
    assert cardspec.validate("email ready", text, markup, readycard.attachments(req, manager=m)) == []
    assert readycard.attachments(req, manager=m) == []
    # The reply says the work is being done, and the work's write waits on its own card.
    assert "being changed" in shown and "once the edit is approved" not in shown
    work, work_markup = card(m, child)
    said = telegram.visible(work)
    assert labels(work_markup) == [WORK_LABEL, "Edit", "Skip"]
    assert work_markup[0][0]["callback_data"] == f"ask:{child.id}:yes"
    assert [(h, r) for h, _l, r in cardspec.blocks_of(work)] == [("I would change", False)]
    assert "Original email\nFrom: Riley Park" in said and "being changed" not in said
    assert "eply" not in said.split("\n")[0] and cardspec.kind_of(child) == "ready"
    assert cardspec.validate("ready", work, work_markup, [], task=cardspec.task_data(m, child)) == []


def work_of(m, req):
    """The request that holds the work an email asks for, beside its reply's."""
    other = [i for i in req.status["prepare"]["family"] if i != req.id]
    assert len(other) == 1
    return m.store.get_request(other[0])


def test_the_incident_with_no_tool_for_the_work_is_its_reply_and_says_nothing_of_the_work(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="", response=dict(RESPONSE, body=LOOKING), work_not_done="no agent here can do it")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=dict(READY, header=(
        "Reply to Riley Park about the club site title is ready")))
    assert check(m, req, SEND, dict(HELD, body=LOOKING))[0] == "deny"
    req = finish(m, req)
    text, markup = card(m, req)
    shown = telegram.visible(text)
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert "not prepared" not in shown and "no agent here" not in shown
    assert "look into" in shown and not replydraft.promises_work({"body": LOOKING})
    assert cardspec.validate("email ready", text, markup, []) == []


def test_a_reply_that_promises_work_its_card_does_not_offer_is_never_held(held_reply, monkeypatch):
    # The incident's reply ("will change ... once the edit is approved") with no write for the work: code's own check.
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="", response=dict(RESPONSE, body=LOOKING), work_not_done="no agent here can do it")
    p = m.store.get_request(req.id).status["prepare"]
    verdict = asyncio.run(prepare.check("mail", p, {"tool": SEND, "args": dict(HELD, body=PROMISING)}))
    assert verdict == {"ok": False, "why": replydraft.PROMISE_WHY}
    assert replydraft.promises_work({"body": PROMISING})


def test_a_promising_direct_draft_is_drafted_again_told_why():
    asked = []

    async def model(system, prompt):
        asked.append(json.loads(prompt))
        body = PROMISING if len(asked) == 1 else LOOKING
        return json.dumps({"response": {"to": ["Riley Park <riley@example.net>"], "cc": [], "subject": "Re: Club",
                                        "body": body}})
    got = asyncio.run(replydraft.direct({"from": "Riley Park", "words": ASK}, ask=model, work_asked=True))
    assert got["body"] == LOOKING and asked[1]["his_change"] == replydraft.PROMISE_WHY


def test_a_mailbox_that_allows_no_send_gives_the_line_and_no_send(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS + [DRAFT])
    req = prepared(m, action="", response=dict(RESPONSE, body=LOOKING))
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": False, "error": "timed out"}))
    req = m.store.get_request(req.id)
    assert readycard.draft_card(req)
    text, markup = card(m, req)
    shown = telegram.visible(text)
    assert "Send" not in labels(markup) and labels(markup) == ["Draft", "Edit", "Skip"]
    assert "This mailbox allows no send from here" in shown
    assert cardspec.validate("email draft", text, markup, []) == []


def test_a_mailbox_that_allows_neither_gives_the_line_and_only_edit_and_skip(held_reply, monkeypatch):
    m = held_reply
    mailbox(monkeypatch, READS)
    req = prepared(m, action="", response=dict(RESPONSE, body=LOOKING))
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": False, "error": "timed out"}))
    text, markup = card(m, m.store.get_request(req.id))
    assert labels(markup) == ["Edit", "Skip"]
    assert "This mailbox allows no draft or send from here" in telegram.visible(text)
    assert cardspec.validate("email draft", text, markup, []) == []
    # Without that line the check refuses the very same card.
    bare = text.replace("This mailbox allows no draft or send from here", "")
    assert "no write among the buttons and no line saying why" in cardspec.validate("email draft", bare, markup, [])


# ---------------------------------------------------------------------------------------------
# the taps on the two cards of one email
# ---------------------------------------------------------------------------------------------

def two_write_card(m, monkeypatch):
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m)
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    assert check(m, req, SITE, dict(SITE_ARGS))[0] == "deny"
    req = finish(m, req)
    text, markup = card(m, req)
    meta = {"ask_request_id": req.id, "telegram_buttons": markup, "card_for": f"#{req.id}",
            "card_hash": askcard.card_hash(req), "card_asks": cardspec.asks_of(markup, req.id)}
    row = m.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:55")
    return req, text, markup


def test_the_works_button_does_the_work_and_the_reply_keeps_its_buttons(held_reply, monkeypatch):
    m = held_reply
    req, text, markup = two_write_card(m, monkeypatch)
    child = work_of(m, req)
    said, buttons = card(m, child)
    meta = {"ask_request_id": child.id, "telegram_buttons": buttons, "card_for": f"#{child.id}",
            "card_hash": askcard.card_hash(child)}
    row = m.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", said, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:56")
    out = asyncio.run(askcard.tap(m, tap_of(child.id, "yes", text=said, msg_id="56")))
    assert out["result"] == "approved"
    assert m.store.get_request(child.id).state != "pending"
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]            # the reply is still his to send
    assert m.store.get_request(req.id).state == "pending"


def test_after_send_the_response_is_labelled_reply_sent():
    text, _ = cardspec.email_card(spec_data())
    after = cardspec.settled(text, "sent", "Sent to Riley Park.")
    assert f"{B0}{cardspec.SENT}{B1}" in after and cardspec.REPLY_HEADING not in telegram.visible(after)
    assert cardspec.validate("email settled", after, None, []) == []
    saved = cardspec.settled(text, cardspec.outcome_of(referent.DRAFTED_LINE), referent.DRAFTED_LINE)
    assert cardspec.outcome_of("In your drafts. Not sent.") == "saved", "a card settled before the line had a label"
    assert cardspec.SAVED in telegram.visible(saved)


# ---------------------------------------------------------------------------------------------
# the check: a table of broken cards, each rule broken once
# ---------------------------------------------------------------------------------------------

def spec_data(**kw):
    orig = originals.email_of(ROW)
    resp = replydraft.as_message(RESPONSE, frm=ACCOUNT)
    data = {"kind": "email ready", "rid": 7, "header": READY["header"], "source": READY["source"],
            "actions": ["Reply to Riley Park about the club site title"],
            "original": orig, "link": "", "response": resp, "steps": READY["plan"], "notes": [],
            "will_do": [], "writes": [{"label": "Send", "data": "ask:7:yes"}, {"label": "Draft", "data": "ask:7:draft"}]}
    data.update(kw)
    return data


def good():
    text, markup = cardspec.email_card(spec_data())
    assert cardspec.validate("email ready", text, markup, []) == []
    return text, markup


def _b(x):
    return f"{B0}{x}{B1}"


def _drop_line(text, line):
    return "\n".join(x for x in text.split("\n") if x != line)


REPLY_AT = _b(cardspec.REPLY_HEADING) + "\n" + _b("From:")
MAIN_AT = _b(cardspec.REPLY_HEADING)


def _swap_blocks(text):
    o = text.index(_b(cardspec.ORIGINAL))
    d = text.index(MAIN_AT)
    return text[:o] + text[d:].rstrip() + "\n\n" + text[o:d].rstrip()


def _second_task(text, heading):
    return text + "\n\n" + _b(heading) + "\nWhat: Change Riley Park's title on the club site"


def _btn(markup, drop=(), add=(), order=None):
    flat = [b for row in markup for b in row if b["text"] not in drop] + list(add)
    if order:
        flat = sorted(flat, key=lambda b: order.index(b["text"]) if b["text"] in order else 99)
    return [flat]


BROKEN = [
    ("no Original email label", lambda t, m, f: (_drop_line(t, _b(cardspec.ORIGINAL)), m, f), "no 'Original email' label"),
    ("misspelt label", lambda t, m, f: (t.replace(_b(cardspec.ORIGINAL), _b("Original Email")), m, f),
     "no 'Original email' label"),
    ("no Draft reply label", lambda t, m, f: (t.replace(REPLY_AT, _b("Draft") + "\n" + _b("From:")), m, f),
     "no 'I would reply' label"),
    ("sections out of order", lambda t, m, f: (_swap_blocks(t), m, f), "sections out of order"),
    ("header lines split", lambda t, m, f: (t.replace("\n" + _b("To:"), "\n\n" + _b("To:"), 1), m, f),
     "header lines not consecutive"),
    ("Sent used", lambda t, m, f: (t.replace(_b("Date:"), _b("Sent:"), 1), m, f), "'Sent' used"),
    ("an unknown header", lambda t, m, f: (t.replace(_b("Date:"), _b("Reply-To:"), 1), m, f), "an unknown header line"),
    ("no To on the draft", lambda t, m, f: (_drop_line(t, f"{_b('To:')} Riley Park <riley@example.net>"), m, f),
     "no 'To' line in the 'I would reply' block"),
    ("a quoted block", lambda t, m, f: (t.replace("Thanks for the note.", telegram.QUOTE_START + "Thanks for the note."
                                                  + telegram.QUOTE_END), m, f), "a quoted block"),
    ("a clip line", lambda t, m, f: (t + "\n\n📎 Draft reply", m, f), "a 📎 line"),
    ("a text file", lambda t, m, f: (t, m, [str(originals.folder() / "r7" / "Draft reply.txt")]), "a text file attached"),
    ("no write and no why", lambda t, m, f: (t, _btn(m, drop=("Send", "Draft")), f),
     "no write among the buttons and no line saying why"),
    ("more than one message", lambda t, m, f: (t.replace("Thanks for the note.", "word " * 900), m, f),
     "more than one message long"),
    ("an identifier", lambda t, m, f: (t.replace("Thanks for the note.", "Ref 3f2b9c1e-7a44-4c1b-9d2e-55aa0c1b2d3e."),
                                       m, f), "an identifier"),
    ("header not bold", lambda t, m, f: (t.replace(B0, "", 1).replace(B1, "", 1), m, f),
     "header not bold"),
    ("label not bold", lambda t, m, f: (t.replace(REPLY_AT, cardspec.REPLY_HEADING + "\n" + _b("From:")), m, f),
     "the 'I would reply' label not bold"),
    ("a second task", lambda t, m, f: (_second_task(t, "I would change"), m, f), cardspec.TASK_RULES["one task"]),
    ("the old heading of a second task", lambda t, m, f: (_second_task(t, "I would also"), m, f),
     cardspec.TASK_RULES["one task"]),
    ("a button for a second task", lambda t, m, f: (t, _btn(m, add=[{"text": "Change title",
                                                                     "callback_data": "ask:8:yes"}]), f),
     cardspec.TASK_RULES["one task"]),
    ("a line about what was not prepared", lambda t, m, f: (
        t + "\n\nThe work it asks for was not prepared: a read was refused", m, f), cardspec.TASK_RULES["not prepared"]),
    ("the header of an older card", lambda t, m, f: (t.replace(B0 + "Suggested task: ", B0, 1), m, f),
     "the header is not 'Suggested task: ' and the action"),
    ("steps on the card at rest", lambda t, m, f: (t.replace("\n\n" + MAIN_AT, "\n\n" + _b(
        cardspec.WHAT_I_DID) + "\n1. Read Riley Park's email\n\n" + MAIN_AT, 1), m, f),
     "a steps section ('What I did') on the card at rest"),
    ("the reply's words with no label", lambda t, m, f: (t.replace(_b("Message:") + "\nHi Riley", "Hi Riley", 1), m, f),
     "has no label ('Message:')"),
    ("a note with no label", lambda t, m, f: (t + "\n\n" + replydraft.NOT_CHECKED, m, f), "a note with no 'Note:' label"),
    ("header name not bold", lambda t, m, f: (t.replace(_b("Subject:") + " Club", "Subject: Club"), m, f),
     "the 'Subject' header not bold"),
    ("no source line", lambda t, m, f: (_drop_line(t, ownertext_trigger() + telegram.ITALIC[0] + "↩ " + READY["source"]
                                                   + telegram.ITALIC[1]), m, f), "no source line"),
    ("three notes", lambda t, m, f: (t + "\n\n" + "\n".join([replydraft.NOT_CHECKED, "Left blank: the date",
                                                             "This mailbox allows no send from here"]), m, f),
     "more than 2 note lines"),
    ("a More button", lambda t, m, f: (t, _btn(m, add=[{"text": "More", "callback_data": "ask:7:more"}]), f),
     "a More button"),
    ("Draft before Send", lambda t, m, f: (t, _btn(m, order=["Draft", "Send", "Edit", "Skip"]), f),
     "Send not before Draft"),
    ("Edit and Skip not last", lambda t, m, f: (t, _btn(m, order=["Edit", "Skip", "Send", "Draft"]), f),
     "buttons not ending in Edit, Skip"),
    ("a Yes button", lambda t, m, f: (t, _btn(m, drop=("Send",), add=[{"text": "Yes", "callback_data": "ask:7:yes"}],
                                          order=["Draft", "Yes", "Edit", "Skip"]), f),
     "a Yes, No, Approve, Reject or Allow button"),
]


def ownertext_trigger():
    from inkbox_claude.gate import ownertext
    return ownertext.TRIGGER


@pytest.mark.parametrize("name,breaks,rule", BROKEN, ids=[b[0] for b in BROKEN])
def test_the_check_names_each_broken_rule(name, breaks, rule, tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    text, markup = good()
    t2, m2, f2 = breaks(text, markup, [])
    problems = cardspec.validate("email ready", t2, m2, f2)
    assert any(rule in p for p in problems), (name, problems)


def test_every_card_kind_is_registered_with_the_rules_every_card_keeps():
    for kind in ("suggestion", "offers", "ready", "fix", "held", "question", "access", "start", "school", "result",
                 "notice", "card") + cardspec.EMAIL_KINDS:
        rules = cardspec.SPECS[kind]["rules"]
        assert {"header", "no quoted block", "no text file", "no identifier", "one message", "one task",
                "never what was not prepared"} <= set(rules)
    for kind in cardspec.EMAIL_KINDS:
        names = [s["name"] for s in cardspec.SPECS[kind]["sections"]]
        assert names[:7] == ["header", "source", "original", "steps", "done", "work", "response"]
        labels_ = [s.get("label") for s in cardspec.SPECS[kind]["sections"] if s.get("label")]
        assert labels_[:4] == [cardspec.ORIGINAL, cardspec.WHAT_I_DID, cardspec.DONE, cardspec.REPLY_HEADING]
        steps = next(s for s in cardspec.SPECS[kind]["sections"] if s["name"] == "steps")
        # A suggested task's steps are never on its card at rest (they stay in its record).
        assert steps["required"] is (kind in ("email own", "email own result", "email result"))
    assert cardspec.REPLY_HEADING == "I would reply"
    assert {"no header", "no button"} <= set(cardspec.validate("access", "", [], []))
    for kind in ownergate.KINDS:            # every other message to him: the same rules, and those all messages keep
        assert set(ownergate.UNIVERSAL) | {"header", "no identifier"} <= set(cardspec.SPECS[kind]["rules"])
    assert {"no header", "no button"} <= set(cardspec.validate("held", "", [], []))
    for kind in ("access", "held"):
        assert "a quoted block" in cardspec.validate(kind, telegram.QUOTE_START + "x" + telegram.QUOTE_END,
                                                     [[{"text": "Run"}]], [])


# ---------------------------------------------------------------------------------------------
# the one place a card is sent: a card that fails is never sent as it is
# ---------------------------------------------------------------------------------------------

def test_the_send_path_refuses_a_hand_made_card_and_sends_the_rebuilt_one(held_reply, monkeypatch, caplog):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    req = finish(m, req)
    # The incident's card, by hand: two unlabelled quoted blocks, a paperclip line, Edit and Skip, two text files.
    made = (B0 + "Change your club site title to Commodore is ready" + B1 + "\n\n↩ Riley Park · email · 5:21 PM\n\n"
            + telegram.QUOTE_START + "From: Riley Park <riley@example.net>\n\n" + ASK + telegram.QUOTE_END + "\n\n"
            + telegram.QUOTE_START + "From: " + ACCOUNT + "\n\n" + PROMISING + telegram.QUOTE_END
            + "\n\n📎 Original email\n📎 Draft reply")
    files = [originals.folder() / "r1" / "Original email - Club.txt", originals.folder() / "r1" / "Draft reply.txt"]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x", encoding="utf-8")
    hand = [[{"text": "Edit", "callback_data": f"ask:{req.id}:edit"}, {"text": "Skip", "callback_data": f"ask:{req.id}:no"}]]
    with caplog.at_level(logging.WARNING):
        text, markup, kept = cardspec.checked(m, req, made, hand, [str(f) for f in files])
    assert kept == []
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert cardspec.validate("email ready", text, markup, kept) == [] and no_quotes(text)
    assert cardspec.ORIGINAL in telegram.visible(text) and cardspec.REPLY_HEADING in telegram.visible(text)
    assert any("broke its rules" in r.message for r in caplog.records)


def test_a_card_the_builder_cannot_make_keep_the_rules_goes_as_the_card_of_what_there_is(held_reply, monkeypatch,
                                                                                          caplog):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    req = finish(m, req)
    real = cardspec.email_card
    calls = []

    def broken(data, where="telegram", *, req=None):
        calls.append(1)
        text, buttons = real(data, where, req=req)
        if len(calls) == 1:
            return text + "\n\n📎 Draft reply", buttons          # the rebuilt card still breaks a rule
        return text, buttons
    monkeypatch.setattr(cardspec, "email_card", broken)
    with caplog.at_level(logging.WARNING):
        text, markup, _ = cardspec.checked(m, req, "hand made", [], [])
    assert cardspec.validate("email ready", text, markup, []) == []
    # What the check found wrong is in the log only (the owner, 2026-12-24), and the reply keeps its own buttons.
    assert cardspec.check_words(text) == [] and "Could not be shown:" not in telegram.visible(text)
    assert labels(markup) == ["Send", "Draft", "Edit", "Skip"]
    assert any(f"#{req.id}: card refused: " in r.message and "a 📎 line" in r.message for r in caplog.records)


def test_the_real_send_to_approver_runs_the_check(tmp_path, monkeypatch):
    from inkbox_claude.gate import manager as manager_mod
    m, channel = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("ARRIVE_WORK_FIRST", "1")
    settings.invalidate()
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    seen = []
    real = cardspec.checked

    def spy(*a, **k):
        out = real(*a, **k)
        seen.append(out)
        return out
    monkeypatch.setattr(cardspec, "checked", spy)
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    sent = [c for c in channel.sent if c[3].get("ask_request_id")]
    assert len(sent) == 1 and seen
    text, meta = sent[0][1], sent[0][3]
    assert no_quotes(text) and "generated_files" not in meta
    assert cardspec.validate("email ready", text, meta["telegram_buttons"], []) == []
    assert isinstance(manager_mod.GateSessionManager.send_to_approver, object)


# ---------------------------------------------------------------------------------------------
# every renderer keeps the rules; none emits a quoted block; no path makes a text file
# ---------------------------------------------------------------------------------------------

def test_every_email_renderer_passes_the_check(held_reply, monkeypatch, tmp_path):
    from tests.test_cards_golden import email_offer, ready_request as golden_ready
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    # the ready card, on Telegram and with no buttons
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    req = finish(m, req)
    for where in ("telegram", "imessage"):
        text, markup = card(m, req, where)
        assert cardspec.validate("email ready", text, markup if where == "telegram" else None, []) == [], where
    # the draft card: Send and Draft, then a reply with a blank (no write, the line says why)
    for body in (LOOKING, "Hi Riley,\n\nHappy to change it. Which date should it show from: [the date to use]?\n\n"
                          "Best,\nAlex"):
        d = prepared(m, action="", response=dict(RESPONSE, body=body))
        asyncio.run(prepare.finish(m, m.store.get_request(d.id), {"ok": False, "error": "timed out"}))
        text, markup = card(m, m.store.get_request(d.id))
        assert cardspec.validate("email draft", text, markup, []) == [], telegram.visible(text)
    # the offer card about an email
    rest, markup, _full, _ = askcard.suggestion_card(email_offer(), 41, "telegram")
    assert cardspec.validate("email offer", rest, markup, []) == []
    assert labels(markup) == ["Draft", "Edit", "Skip"]
    plain, _, _, _ = askcard.suggestion_card(email_offer(), 41, "imessage")
    assert cardspec.validate("email offer", plain, None, []) == []
    # the result about an email
    greq, _confirm = golden_ready()
    text = readycard.result_text(greq, {"header": "Prep for your call with Riley Park is ready",
                                        "source": "Riley Park · email · 5:21 PM", "plan": ["Read the email", "Wrote it"],
                                        "result": "Riley runs the regatta list. Ask about the dates."})
    assert cardspec.validate("email result", text, None, []) == []


def test_no_renderer_emits_a_quoted_block(held_reply, monkeypatch):
    from tests.test_cards_golden import email_offer
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    req = prepared(m)
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    assert check(m, req, SITE, dict(SITE_ARGS))[0] == "deny"
    req = finish(m, req)
    texts = [card(m, req)[0], card(m, req, "imessage")[0], askcard.suggestion_card(email_offer(), 41, "telegram")[0],
             askcard.original_part({"kind": "original", "head": "Riley Park · 5:21 PM", "text": ASK}, "telegram"),
             askcard._q("their words", expandable=True), askcard.plain_quote("a > b"),
             emailcard.block(originals.email_of(ROW), "telegram")]
    for t in texts:
        assert no_quotes(t), telegram.visible(t)[:200]
    # Nothing that is sent can carry a quoted block: Markdown quotes and tags become plain lines.
    clean, ents = tgformat.format_text("> their words\n> on two lines\n\n<blockquote>more</blockquote>")
    assert not [e for e in ents if "blockquote" in e["type"]] and "their words" in clean
    payload = telegram.no_quotes("sendMessage", {"text": "<blockquote expandable>x</blockquote>", "parse_mode": "HTML",
                                                 "entities": [{"type": "expandable_blockquote", "offset": 0, "length": 1}]})
    assert payload == {"text": "x", "parse_mode": "HTML"}
    assert "<blockquote" not in telegram.to_html(telegram.QUOTE_START + "x" + telegram.QUOTE_END + telegram.BLOCK[0])


def test_no_path_produces_a_text_file_for_text(held_reply, monkeypatch, tmp_path):
    m = held_reply
    mailbox(monkeypatch, READS + [SEND, DRAFT])
    orig = original()
    draft = originals.draft(DOING, email=replydraft.as_message(RESPONSE, frm=ACCOUNT))
    assert originals.files(originals.stored([orig, draft], "spec-files")) == []
    pdf = tmp_path / "work" / "regatta.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 the regatta list")
    assert originals.files([orig, originals.file(str(pdf))]) == [str(pdf)]      # a real file still goes
    req = prepared(m, action="")
    assert m.store.note_prepared_why(req.id, "Riley asked today.", ready=READY)
    assert check(m, req, SEND, dict(HELD))[0] == "deny"
    req = finish(m, req)
    assert readycard.attachments(req, manager=m) == []
    assert not hasattr(readycard, "words_file") and not hasattr(readycard, "result_attachments")
    # A long result is whole on its card, which goes on over several messages, never a file.
    long = "\n\n".join(f"Paragraph {i}. " + "The regatta list has one row per crew and boat. " * 12 for i in range(14))
    plain = prepared(m, action="")
    p = dict(m.store.get_request(plain.id).status["prepare"])
    p["item"] = {"key": "notes:n-1", "title": "Regatta notes"}
    p.pop("original", None)
    m.store.put_status(plain.id, "prepare", p)
    m.store.put_status(plain.id, "feed_source", "meetings")
    shown = readycard.result_text(m.store.get_request(plain.id),
                                  {"header": "Regatta notes summary is ready", "source": "Notes · 5:21 PM",
                                   "plan": ["Read the notes", "Wrote the summary"], "result": long})
    assert len(cardspec.continued(shown)) > 1 and telegram.visible(shown).count("Paragraph 13.") == 1
    assert not list(originals.folder().rglob("*(full text).txt"))
    assert cardspec.text_file(str(originals.folder() / "r9" / "Draft reply.txt"))
    assert not cardspec.text_file(str(pdf))


# ---------------------------------------------------------------------------------------------
# one builder: nothing else lays out a card about an email
# ---------------------------------------------------------------------------------------------

GATE = Path(__file__).resolve().parents[1] / "inkbox_claude" / "gate"
LAYOUT = {"render", "block", "header_lines"}          # the email layout primitives (gate/emailcard.py)


@pytest.mark.slow
def test_no_function_other_than_the_builder_produces_an_email_card():
    for name in ("email_card_parts", "email_draft_part"):
        assert not hasattr(askcard, name), name
    offenders = []
    for path in sorted(GATE.rglob("*.py")):
        if path.name in ("cardspec.py", "emailcard.py", "writekinds.py"):
            continue
        _, tree = source_scan.parsed(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in LAYOUT \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "emailcard":
                offenders.append(f"{path.name}:{node.lineno} emailcard.{node.func.attr}")
            if isinstance(node, ast.Constant) and node.value in (cardspec.ORIGINAL, cardspec.REPLY_HEADING, cardspec.SENT,
                                                                 cardspec.SAVED):
                offenders.append(f"{path.name}:{node.lineno} {node.value!r}")
    # One label elsewhere is not a card about an email: the console's name for the kind of result a saved draft is
    # ("Draft saved", gate/results.py). The heading of a reply he would send is the write table's (writekinds.WOULD).
    assert offenders == ["results.py:71 'Draft saved'"], offenders
