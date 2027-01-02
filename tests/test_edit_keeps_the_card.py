"""Edit on a card keeps the card, and what he types after it is carried out as his own ask (gate/editanswer.py).

The miss this guards (2026-12-19): an Edit tap replaced the card's whole text with "Changes?"; his answer "don't reply
to this email, delete it" was answered with a holding line, the card was put back with "Revised. The new card
follows." and no card followed, the delete ended as "not a change a card can carry out", and the notice said only
that his email's ask could not be done, over a source line with its separators gone. Now:

* a tap on Edit leaves the card's text and buttons as they are and asks in a reply on the card;
* a changed reply gives a new card, and only then does the older card say it was replaced;
* "don't reply" closes the suggestion as his Skip does, with a true line on the card and no new card;
* "delete it" is a change to the email itself: requested on a card whose button is that delete, never dropped;
* both at once: no reply, the delete requested, one card that says both;
* a write that truly cannot be prepared gives a notice with the reason and the next step, its source line whole;
* the floor under his message waits for the outcome instead of a holding line.

Everything is made up: people, addresses, mailboxes and their tools (the test registry's). Nothing is sent anywhere.
"""
from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, blockedwrites, cardrules, cardspec, dmfloor, editanswer, notdone, outcomes,
                                prepare, readycard, wording, writekinds)
from tests.test_askcard import OWNER_TG, cards, deliver_card, tap_of  # noqa: F401
from tests.test_card_spec import ACCOUNT, HELD, READY, SEND, SERVER, card, labels
from tests.test_draft_button import held_reply  # noqa: F401
from tests.test_mail_work_scopes import OWNER_ADDR, held_by_run, m, person, start  # noqa: F401
from tests.test_prepare import manager  # noqa: F401
from tests.test_referent import owner  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
LABELS_TOOL = f"mcp__{SERVER}__modify_gmail_message_labels"
ASKS = "Can you write a short note back to the club saying I got the schedule?"
NOTE = ("Hi all,\n\nGot the schedule, thanks. See you Saturday.\n\nBest,\nAlex")
SHORTER = "Hi all,\n\nGot it, thanks.\n\nBest,\nAlex"


@pytest.fixture
def e(m, monkeypatch):
    """The mail fixture, with the held write's check answering by code (no model) and the floor fresh."""
    monkeypatch.setattr(prepare, "check", AsyncMock(return_value={"ok": True, "why": "checked"}))
    dmfloor.reset()
    yield m
    dmfloor.reset()


def own_card(m):
    """His own email, its reply held on its card, the card delivered to his chat as message 55."""
    req = start(m, f"Alex Gray <{OWNER_ADDR}>", action=None, gist=ASKS, task="Reply to the club as he asked.")
    assert m.store.note_prepared_why(req.id, "He asked for a short note back.", ready=READY)
    assert held_by_run(m, req, SEND, {**HELD, "body": NOTE})[0] == "deny"
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    req = m.store.get_request(req.id)
    assert req.state == "pending" and readycard.own_email(req)
    text, _markup = card(m, req)
    body = deliver_card(m, req.id, text)
    return req, body


def message_id(req):
    return req.status["prepare"]["item"]["key"].split(":", 1)[1]


def trash_args(req, mid=None):
    return {"user_google_email": ACCOUNT, "message_id": mid or message_id(req), "add_label_ids": ["TRASH"],
            "remove_label_ids": ["INBOX"]}


def tap_edit(m, req):
    out = asyncio.run(askcard.tap(m, tap_of(req.id, "edit")))
    assert out["result"] == "editing"
    return m.store.get_request(req.id)


def answer(m, req, words):
    """His words after Edit, as the fixed handler hands them on (an answer event; its Decide step revises the
    request and starts its run, a stub here)."""
    asyncio.run(m.take_card_edit(None, m.store.get_request(req.id), words))
    fresh = m.store.get_request(req.id)
    assert fresh.state == "approved" and fresh.status["prepare"]["change"] == words
    return fresh


def run_ends(m, req, *, reason, no_reply=False, calls=()):
    """The run with his words: its calls (each decided by the hook), then its ending, then the run's end."""
    for tool, args in calls:
        got = held_by_run(m, req, tool, args)
        assert got[0] == "deny", got
    outcomes.nothing_to_send({"reason": reason, **({"no_reply": True} if no_reply else {})}, m,
                             m.store.get_request(req.id))
    m.store.set_state(req.id, "running")
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True, "quiet_reason": reason}))
    # What the older card says as a new card goes out (manager.send_to_approver, during the run's end).
    m.replaced = editanswer.replaced_line(m.store.get_request(req.id))
    asyncio.run(editanswer.after_run(m, req.id))
    return m.store.get_request(req.id)


def told(m):
    return [c for c in m.send_to_approver.call_args_list]


# ---------------------------------------------------------------------------------------------
# the tap: the card stays, the question is its own reply
# ---------------------------------------------------------------------------------------------

def test_a_tap_on_edit_leaves_the_card_byte_for_byte_and_asks_in_a_reply_on_it(e):
    req, body = own_card(e)
    row = e.store.newest_card(req.id)
    e.send_to_approver.reset_mock()
    req = tap_edit(e, req)
    assert e.calls["edits"] == []                                  # the card he reads is never touched
    assert e.store.newest_card(req.id)["text"] == row["text"] == body
    (text,), kw = e.send_to_approver.call_args.args, e.send_to_approver.call_args.kwargs
    assert text == editanswer.QUESTION and kw["channel"] == "telegram" and kw["kind"] == "reply"
    meta = kw["extra_meta"]
    assert meta["telegram_reply_to"] == "55" and meta[editanswer.QUESTION_META] == req.id
    assert not kw.get("ask")                                       # not a card of its own: it hangs off the card
    assert req.status[editanswer.CARD_KEY] == f"tg:{OWNER_TG}:55" and req.status.get("card_edit_at")


def test_no_card_button_replaces_a_cards_text_with_a_fixed_line():
    # Every edit of a card in the tap handlers lays out the card's own text (settled, opened, folded, re-laid); none
    # writes a literal in its place, the way Edit once wrote "Changes?".
    tree = ast.parse((ROOT / "inkbox_claude/gate/askcard.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "edit_message":
            text = node.args[2] if len(node.args) > 2 else None
            assert text is not None and not isinstance(text, ast.Constant), ast.dump(node)[:200]


def test_the_question_hangs_off_the_card_a_reply_on_it_is_a_reply_on_the_card(e):
    req, _ = own_card(e)
    row = e.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", "Changes?",
                             {editanswer.QUESTION_META: req.id}, "reply")
    e.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:56")
    assert e.ask_pointed_at({"reply_to_message_id": f"tg:{OWNER_TG}:56"}) == {"request": req.id}
    assert e.ask_pointed_at({"reaction": "+1", "reply_to_id": f"tg:{OWNER_TG}:56"}) == {}   # a tapback is not


# ---------------------------------------------------------------------------------------------
# his words: a changed reply, no reply, a change to the email itself, both
# ---------------------------------------------------------------------------------------------

def test_a_wording_change_gives_a_new_card_and_nothing_is_promised_before_it(e):
    req, _ = own_card(e)
    tap_edit(e, req)
    req = answer(e, req, "make it shorter")
    assert e.calls["edits"] == []                                  # nothing said on the card before the outcome
    assert "his own instruction about this item" in req.prompt          # the run reads his words as his ask
    req = run_ends(e, req, reason="Held the shorter reply.", calls=[(SEND, {**HELD, "body": SHORTER})])
    assert req.state == "pending"                                  # the new card is out, waiting on his tap
    text, markup = card(e, req)
    assert SHORTER.split("\n")[2] in telegram.visible(text) and "Send" in labels(markup)
    assert e.replaced == editanswer.REPLACED                       # what the older card says as the new one goes
    assert not editanswer.marked(req)


def test_dont_reply_closes_it_as_skipped_with_a_true_line_and_no_new_card(e):
    req, _ = own_card(e)
    tap_edit(e, req)
    req = answer(e, req, "don't reply to this")
    e.send_to_approver.reset_mock()
    said = "You asked not to reply, so no reply was written."
    req = run_ends(e, req, reason=said, no_reply=True)
    assert req.state == "rejected"                                 # the record a Skip makes
    from inkbox_claude.gate import suggestions
    assert suggestions._rows(e.store, "SELECT outcome FROM prepared_actions WHERE request_id=?",
                             (req.id,))[0]["outcome"] == "declined"
    assert e.calls["edits"][-1][2].endswith(editanswer.SKIPPED)
    assert [c.args[0] for c in told(e)] == [said]                  # one line answers him, the run's own
    assert not any(c.kwargs.get("ask") for c in told(e))           # nothing more is proposed


def test_delete_it_is_requested_on_a_card_whose_button_is_that_delete(e):
    req, _ = own_card(e)
    tap_edit(e, req)
    req = answer(e, req, "delete it")
    got = held_by_run(e, req, LABELS_TOOL, trash_args(req))
    assert got[2] == "prepare_outside"                             # held with its exact call, never dropped
    assert not blockedwrites.not_prepared(e.store.get_request(req.id))
    req = run_ends(e, req, reason="Moved nothing yet: the delete waits on your tap.")
    assert req.state == "pending" and req.status["confirm"]["tool"] == LABELS_TOOL
    assert req.status["confirm"]["args"] == trash_args(req)
    text, markup = card(e, req)
    assert labels(markup)[0] == "Delete"
    assert "Move the email about Club to Trash" in telegram.visible(text)
    e.caller.perform.assert_not_awaited()                          # nothing carried out before his tap


def test_dont_reply_and_delete_it_does_both_and_tells_him_once(e):
    req, _ = own_card(e)
    tap_edit(e, req)
    req = answer(e, req, "don't reply to this email, delete it")
    e.send_to_approver.reset_mock()
    # The run declares its card's fields before its held write, as every prepared run does (prepare.READY_LINE).
    assert e.store.note_prepared_why(req.id, "He asked for the email to be deleted instead of a reply.", ready={
        "header": "Your email about Club goes to Trash, with no reply", "source": READY["source"],
        "plan": ["Read your change to the card", "Wrote no reply, as you asked", "Prepared moving the email to Trash"]})
    req = run_ends(e, req, no_reply=True, calls=[(LABELS_TOOL, trash_args(req))],
                   reason="You asked to delete the email instead of replying, so no reply was written.")
    assert req.state == "pending" and req.status["prepare"][editanswer.NO_REPLY]
    text, markup = card(e, req)
    assert labels(markup) == ["Delete", "Edit", "Skip"]            # no Send, no Draft: no reply at his word
    assert cardspec.validate("email own", text, markup, []) == []
    cards_ = [c for c in told(e) if c.kwargs.get("kind") == "approval" or c.kwargs.get("ask")]
    assert len(told(e)) == 1 and len(cards_) == 1                   # one message: the card
    shown = telegram.visible(text)
    assert "Your email about Club goes to Trash, with no reply" in shown and "Wrote no reply, as you asked" in shown
    line = e.replaced
    assert line.startswith("No reply was written, at your word.") and "move the email about Club to Trash" in line
    assert "new card follows" not in line.lower()


def test_someone_elses_email_dont_reply_archive_it_gets_no_reply_added_by_code(e):
    person(e, "Riley Park", "riley@example.net", "member", [])
    req = start(e, "Riley Park <riley@example.net>", action=None, gist="See you all Saturday.",
                task="Reply to Riley Park.")
    assert e.store.note_prepared_why(req.id, "Riley wrote to the club.", ready=READY)
    assert held_by_run(e, req, SEND, HELD)[0] == "deny"
    asyncio.run(prepare.finish(e, e.store.get_request(req.id), {"ok": True}))
    deliver_card(e, req.id, card(e, e.store.get_request(req.id))[0])
    tap_edit(e, req)
    req = answer(e, req, "don't reply, just archive it")
    archive = {"user_google_email": ACCOUNT, "message_id": message_id(req), "remove_label_ids": ["INBOX"]}
    req = run_ends(e, req, no_reply=True, calls=[(LABELS_TOOL, archive)],
                   reason="No reply was written, as you asked; the archive waits on your tap.")
    assert req.state == "pending" and req.status["confirm"]["tool"] == LABELS_TOOL
    text, markup = card(e, req)
    assert labels(markup) == ["Archive", "Edit", "Skip"]
    assert "Archive the email from Riley Park about Club" in telegram.visible(text)
    # What he asked for on Edit: its card keeps its own header (not a suggested task) and is laid out by the one
    # spec, its write under its own phrase.
    assert not telegram.visible(text).startswith("Suggested task: ")
    assert cardspec.blocks_of(text)[0][0] == "I would archive"
    assert cardspec.validate(cardspec.kind_of(e.store.get_request(req.id)), text, markup, []) == []


# ---------------------------------------------------------------------------------------------
# a write that truly cannot be prepared: the reason and the next step
# ---------------------------------------------------------------------------------------------

def test_a_change_to_another_email_is_not_prepared_and_the_notice_says_why_with_the_next_step(e):
    req, _ = own_card(e)
    tap_edit(e, req)
    req = answer(e, req, "don't reply, delete the older one from last week")
    got = held_by_run(e, req, LABELS_TOOL, trash_args(req, mid="msg-older-1"))
    assert got[2] == "not_prepared"                                # not this item's email: never on a card
    e.send_to_approver.reset_mock()
    said = "No reply was written. The older email could not be moved to Trash from this run."
    req = run_ends(e, req, reason=said, no_reply=True)
    (text,), kw = told(e)[-1].args, told(e)[-1].kwargs
    head = telegram.visible(text.split("\n", 1)[0]).strip()
    assert cardrules.header_problem(head) == "" and head == "Email about Club: could not be done"
    shown = telegram.visible(text)
    assert "↩ " in shown and " · email · " in shown              # the source line keeps its separators
    assert said.split(". ")[1] in shown                            # the reason: the run's own words
    assert "Blocked:" in shown                                         # labelled, never bare
    assert kw["exact"] is True                                     # sent as laid out, its marks kept
    buttons = [b["text"] for row in kw["buttons"] for b in row]
    assert len(buttons) == 2 and buttons[1] == "Not now" and kw["extra_meta"]["reply_action"]
    assert e.calls["edits"][-1][2].split("\n")[-1].startswith("Not done: no reply was written.")
    assert buttons[0] == "Move another email to Trash"


def test_a_not_done_notice_is_never_bare():
    req = SimpleNamespace(id=7, state="done", status={"feed_source": "mail", "prepare": {
        "item": {"key": f"{SERVER}:msg-x", "title": "Quarterly budget review of every regional office and team",
                 "detail": "Dana Lee <dana@example.org>", "when": "2026-12-18T22:21:00+00:00"}}})
    lines = notdone.reason_lines(req, "")
    assert lines and all(x.strip() for x in lines)
    assert cardrules.header_problem(notdone.header(req)) == ""


# ---------------------------------------------------------------------------------------------
# the write kinds a card can request for one email
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool,args,kind,label", [
    (LABELS_TOOL, {"message_id": "m1", "add_label_ids": ["TRASH"]}, "delete", "Delete"),
    (LABELS_TOOL, {"message_id": "m1", "remove_label_ids": ["INBOX"]}, "archive", "Archive"),
    (LABELS_TOOL, {"message_id": "m1", "remove_label_ids": ["UNREAD"]}, "mark_read", "Mark read"),
    (LABELS_TOOL, {"message_id": "m1", "add_label_ids": ["Label_12"]}, "label", "Label"),
    (f"mcp__{SERVER}__batch_modify_gmail_message_labels", {"message_ids": ["m1"], "add_label_ids": ["TRASH"]},
     "delete", "Delete"),
    ("mcp__example-mail__trash_message", {"id": "m1"}, "delete", "Delete"),
    ("mcp__example-mail__forward_email", {"id": "m1", "to": "sam@example.org"}, "send", "Send"),
])
def test_each_change_to_one_email_has_its_kind_and_button(tool, args, kind, label):
    assert writekinds.mailbox_kind(tool, args) == kind
    assert writekinds.of_call(tool, args) == kind and writekinds.label(kind) == label


def test_a_change_on_another_mailbox_or_to_other_emails_is_not_the_items_change(e):
    req, _ = own_card(e)
    assert blockedwrites.item_change(req, LABELS_TOOL, trash_args(req)) == "delete"
    assert blockedwrites.item_change(req, "mcp__other-google__modify_gmail_message_labels", trash_args(req)) == ""
    assert blockedwrites.item_change(req, LABELS_TOOL, trash_args(req, mid="msg-other")) == ""
    assert blockedwrites.item_change(req, f"mcp__{SERVER}__send_gmail_message", HELD) == ""


# ---------------------------------------------------------------------------------------------
# the floor under his message, and the promise that is never made
# ---------------------------------------------------------------------------------------------

def test_the_floor_waits_for_the_outcome_of_his_answer(tmp_path):
    from test_gate import make_manager
    m, sent = make_manager(tmp_path)
    chat, meta = "tg:4040", {"sender": "telegram:4040", "to": "4040", "telegram_chat_id": "4040",
                             "telegram_user_id": "4040", "conversation_kind": "direct"}
    s = m.get(chat)
    s.mode, s.reply_meta = "telegram", dict(meta)
    s.inbound_id = m.store.add_message(s.record_id, "inbound", "don't reply to this email, delete it", "telegram")
    task = m.store.create_task("a card")
    req = m.store.create_request(chat_id=chat, sender=meta["sender"], sender_name="Alex", mode="telegram",
                                 subject="", original_message="x", summary="A card", scopes=["web"], prompt="P",
                                 state="running", task_id=task["id"])
    dmfloor.reset()
    dmfloor.answer_carried(s, req.id)
    assert asyncio.run(dmfloor.after_inbound(m, s, "don't reply to this email, delete it", time.time() - 0.5)) \
        == "owed"
    assert not [x for x in sent if x[1] == wording.dm_floor_line("taken")]     # no holding line
    m.store.set_state(req.id, "done")
    assert asyncio.run(dmfloor.after_answer(m, req.id)) == "done"              # nothing was said: its outcome is
    assert asyncio.run(dmfloor.after_answer(m, req.id)) == ""                  # once
    dmfloor.reset()


def test_no_path_promises_a_new_card_before_it_exists():
    for path in (ROOT / "inkbox_claude/gate").glob("*.py"):
        if path.name == "editanswer.py":
            continue                                   # its docstring quotes the old line it replaces
        assert "The new card follows" not in path.read_text(), path.name
