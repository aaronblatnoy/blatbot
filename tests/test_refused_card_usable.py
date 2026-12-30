"""An approval he can always read and always approve.

The owner, 2026-12-24, of a card for a held merge whose body was the check's own sentence ("Could not be shown: no
'Repository' line in the 'I would merge' block; ...") with Edit and Skip and nothing to approve: "legitimately what am i
supposed to do with this?" So:

* every write a tool can hold is laid out from that tool's own argument names (CALLS: one per kind of card and tool), a
  GitHub connection's merge with its repository, its pull request's number and title, how it is merged and what it changes;
* a card that still breaks a rule after it was built again is said from the held call itself, in plain words, with the
  write's own button, Edit and Skip (cardspec.last_resort);
* the check's own words are never on a card (cardspec.check_words), whatever sends it.

Made-up people, repositories, connections and ids only; no model is called and nothing is sent anywhere."""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import json
import logging
import re

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (approvalcard, askcard, cardids, cardspec, channels, codework, heldcall, outcomes,
                                writekinds)
from inkbox_claude.gate.writekinds import WOULD
from tests.test_approval_card_format import hold, labels, laid
from tests.test_arrive import _manager
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_card_answer_event import m, settle_tasks  # noqa: F401
from tests.test_prepare import make_request, manager  # noqa: F401

SHA = "4be1c0d9a87f6e5d4c3b2a190817263544536271"
MERGE = "mcp__github__merge_pull_request"
MERGE_ARGS = {"owner": "example", "repo": "trail-map", "pullNumber": 41, "merge_method": "squash", "expectedHeadSha": SHA}
PULL = {"title": "Fix the legend colors", "baseRefName": "main",
        "body": "## What\n\nThe legend uses the same colors as the trails. It was one shade off.\n"}


@pytest.fixture(autouse=True)
def gh(monkeypatch):
    """What reading a pull request answers: PULL, never the network. The calls made are kept."""
    asked = []

    async def answer(args, timeout=60.0):
        asked.append(list(args))
        return answer.code, answer.out
    answer.code, answer.out, answer.asked = 0, json.dumps(PULL), asked
    monkeypatch.setattr(codework, "_gh", answer)
    return answer


# ---------------------------------------------------------------------------------------------
# the merge
# ---------------------------------------------------------------------------------------------

def test_a_connections_merge_says_the_repository_the_pull_request_the_method_and_what_it_changes(m, gh):  # noqa: F811
    req = hold(m, MERGE, MERGE_ARGS)
    text, markup, _full = laid(m, req)
    shown = telegram.visible(text)
    assert shown.split("\n")[0] == "Approval needed: Merge pull request 41 into example/trail-map"
    assert ("I would merge\nRepository: example/trail-map\nPull request: Number 41\nTitle: Fix the legend colors\n"
            "Method: Squash\n\nSummary: The legend uses the same colors as the trails.\n"
            "Merging it: puts this on the main branch.") in shown
    assert "https://github.com/example/trail-map/pull/41" in text and SHA not in text
    assert labels(markup) == ["Merge", "Edit", "Skip"]
    req = m.store.get_request(req.id)
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == []
    assert cardspec.checked(m, req, text, markup, None)[0] == text
    # Read once and kept: laying the card out again (a reminder, More) reads nothing.
    laid(m, req)
    assert len(gh.asked) == 1 and gh.asked[0][:3] == ["pr", "view", "41"]


@pytest.mark.parametrize("out", ["", "not json", "[]"])
def test_a_pull_request_that_cannot_be_read_still_has_its_whole_card(m, gh, out):  # noqa: F811
    gh.code, gh.out = (1 if not out else 0), out
    req = hold(m, MERGE, MERGE_ARGS)
    text, markup, _full = laid(m, req)
    shown = telegram.visible(text)
    assert "Repository: example/trail-map\nPull request: Number 41\nMethod: Squash\n\nSummary: " in shown
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == []


@pytest.mark.parametrize("args", [
    {"owner": "example", "repo": "trail-map", "pullNumber": 41},
    {"owner": "example", "repo": "trail-map", "pull_number": "41"},
    {"repository": "example/trail-map", "pr_number": 41},
    {"repo": "https://github.com/example/trail-map", "number": 41.0},
    {"pr": "https://github.com/example/trail-map/pull/41"},
    {"url": "https://github.com/example/trail-map/pull/41"}])
def test_a_pull_request_is_read_from_any_tools_argument_names(args):
    got = writekinds.pull_of(args)
    assert (got["repo"], got["number"], got["url"]) == ("example/trail-map", "41",
                                                        "https://github.com/example/trail-map/pull/41")


def test_only_a_pull_request_is_merged_as_one():
    assert writekinds.merges_pull(MERGE) and writekinds.merges_pull(codework.MERGE_TOOL)
    assert not writekinds.merges_pull("mcp__crm__crm_merge_records")
    assert not writekinds.merges_pull("mcp__example__duplicate_contacts_merge")


# ---------------------------------------------------------------------------------------------
# every kind of card, from each tool that can hold one
# ---------------------------------------------------------------------------------------------

EVENT = {"title": "Dock repair", "startTime": "2026-12-28T15:00:00-05:00", "endTime": "2026-12-28T16:00:00-05:00",
         "location": "North dock", "description": "Bring the spare cleats."}
RECORD = "6f1d2c3b-4a59-4e68-8d77-9c0b1a2f3e4d"
MAILARGS = {"to": "dana@example.org", "subject": "Heats", "body": "Hi Dana,\n\nEight on Saturday."}
# (tool, its arguments as that tool names them, how it was held, the phrase its work stands under, its button, words shown)
CALLS = [
    (MERGE, MERGE_ARGS, "write", "merge", "Merge", "Repository: example/trail-map"),
    ("mcp__gh__merge_pr", {"repo": "example/trail-map", "pr_number": 41}, "write", "merge", "Merge", "Pull request: Number 41"),
    (codework.MERGE_TOOL, {"pr": "https://github.com/example/trail-map/pull/41", "repo": "example/trail-map",
                           "summary": "Fixes the legend"}, "merge", "merge", "Merge", "Summary: Fixes the legend."),
    ("mcp__crm__crm_merge_records", {"object": "people", "ids": [RECORD], "priority_id": RECORD}, "write", "change",
     "Merge", "Object: people"),
    ("mcp__example__duplicate_contacts_merge", {"contacts": [{"master_contact_id": SHA[:24], "duplicate_contact_ids": [
        SHA[4:28]]}]}, "write", "change", "Merge", "What: Merge duplicate contacts on Example"),
    ("mcp__github__create_pull_request", {"owner": "example", "repo": "trail-map", "title": "Fix the legend",
                                          "head": "fix/legend", "base": "main", "body": "One shade off."}, "write", "change",
     "Open PR", "What: Open a pull request in example/trail-map\nTitle: Fix the legend\nBranch: fix/legend → main"),
    ("mcp__github__add_issue_comment", {"owner": "example", "repo": "trail-map", "issue_number": 7,
                                        "body": "Fixed in the next build."}, "send", "change", "Send",
     "Body: Fixed in the next build."),
    ("mcp__linkedin__li_publish_post", {"text": "Heats start at eight.", "confirm": True}, "send", "post", "Post",
     "Message: Heats start at eight."),
    ("mcp__linkedin__li_publish_post", {"text": "Heats start at eight.", "confirm": True}, "destructive", "post", "Post",
     "Message: Heats start at eight."),
    ("mcp__linkedin__li_delete_post", {"post_urn": "urn:example:post:7000000000000000001", "confirm": True}, "write", "delete",
     "Delete", "What: Delete a post on "),
    ("mcp__instagram__ig_publish_post", {"creation_id": "17890001112223334", "confirm": True}, "send", "change", "Post",
     "What: Publish"),
    ("mcp__crm__crm_tasks_post", {"title": "Call the marina", "description": "Ask about the crane.", "limit": 5}, "write",
     "change", "Post", "Call the marina"),
    ("mcp__school__bs_post_discussion", {"course": "Marine Biology", "forum_id": 12, "topic_id": 34, "subject": "Tides",
                                         "message": "The moon pulls."}, "send", "post", "Post",
     "To: Marine Biology discussion\nSubject: Tides"),
    ("mcp__school__bs_reply_discussion", {"course": "Marine Biology", "forum_id": 12, "topic_id": 34, "parent_post_id": 56,
                                          "message": "I agree."}, "send", "post", "", "Message: I agree."),
    ("mcp__school__bs_submit_assignment", {"course": "Marine Biology", "assignment": "Lab 3", "file_paths": [
        "/tmp/Lab 3.pdf"]}, "write", "submit", "Submit", "Course: Marine Biology\nAssignment: Lab 3"),
    ("mcp__events__create_event", EVENT, "write", "create", "Create", "Event: Dock repair\nWhen: Mon 12/28 3:00 PM"),
    ("mcp__events__update_event", {"id": RECORD, **EVENT}, "write", "change", "", "Event: Dock repair"),
    ("mcp__events__delete_event", {"id": RECORD}, "write", "delete", "Delete", "Event: "),
    ("mcp__cal__manage_event", {"action": "create", "summary": "Dock repair", "start_time": EVENT["startTime"]}, "write",
     "create", "Create", "Event: Dock repair"),
    ("mcp__cal__manage_event", {"action": "delete", "event_id": "abc123def456ghi789"}, "write", "delete", "Delete", "Event: "),
    ("mcp__cal__manage_event", {"action": "respond", "response": "accepted", "summary": "Dock repair"}, "write", "change", "",
     "Your answer: accept"),
    ("mcp__crm__crm_create_person", {"first_name": "Dana", "last_name": "Reyes", "company_id": RECORD}, "write", "change",
     "Create", "First name: Dana"),
    ("mcp__crm__crm_create_note", {"title": "Call", "body": "Dana will call back."}, "write", "change", "Create",
     "Body: Dana will call back."),
    ("mcp__crm__crm_delete_person", {"id": RECORD}, "write", "delete", "Delete", "What: Delete"),
    ("mcp__crm__crm_delete_email_draft", {"id": RECORD}, "write", "delete", "Delete", "What: Delete"),
    ("mcp__mail__send_email", MAILARGS, "send", "message", "Send", "Message:\nHi Dana,"),
    ("mcp__mail__draft_gmail_message", MAILARGS, "write", "save", "Draft", "To: dana@example.org"),
    ("mcp__host__telegram_send", {"chat": "Lakeside crew", "text": "Eight on Saturday."}, "send", "message", "Send",
     "To: Lakeside crew\nOn: Telegram"),
    ("mcp__inkbox__inkbox_send_sms", {"to": "+12125550123", "text": "Eight on Saturday."}, "send", "message", "Send",
     "Message: Eight on Saturday."),
    ("mcp__inkbox__inkbox_send_imessage", {"to": "Dana Reyes", "text": "Eight on Saturday."}, "send", "message", "",
     "To: Dana Reyes"),
    ("mcp__inkbox__inkbox_place_call", {"to_number": "+12125550123", "purpose": "Ask when the crane is free"}, "send",
     "change", "", "Purpose: Ask when the crane is free"),
    ("mcp__team__reply_chat", {"thread_id": RECORD, "message": "On it."}, "send", "change", "Send", "Message: On it."),
    ("mcp__host__start_agent", {"repo": "example/trail-map", "brief": "Fix the legend."}, "agent", "start", "Start",
     "Repository: example/trail-map\n\nWill do:"),
    ("mcp__host__start_work", {"brief": "Collect the tide tables."}, "write", "start", "Start", "Will do:"),
    ("mcp__files__create_drive_file", {"file_name": "Tide table", "content": "High at six."}, "write", "save", "Create drive file",
     "Content: High at six."),
    ("mcp__deploys__deploy", {"tag_or_uuid": RECORD, "wait": True}, "destructive", "change", "", "What: Redeploy"),
    ("mcp__billing__pay_invoice", {"invoice": "Crane hire", "amount": 120}, "destructive", "pay", "Pay", "Amount: 120"),
]


@pytest.mark.parametrize("tool,args,how,phrase,button,words", CALLS, ids=[f"{c[3]}-{c[0]}-{c[2]}" for c in CALLS])
def test_every_tool_fills_its_card_from_its_own_arguments(m, tool, args, how, phrase, button, words):  # noqa: F811
    req = hold(m, tool, args)
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": tool, "args": dict(args), "kind": how}})
    req = m.store.get_request(req.id)
    text, markup, _full = laid(m, req)
    req = m.store.get_request(req.id)
    shown = telegram.visible(text)
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == [], shown
    assert WOULD[phrase] in shown.split("\n") and words in shown, shown
    assert not button or labels(markup)[0] == button, labels(markup)
    assert [b for b in labels(markup) if b != "More"][-1] == "Skip" and not cardids.find(shown)


@pytest.mark.parametrize("how", ["", "send", "destructive"])
@pytest.mark.parametrize("tool", sorted({c[0] for c in CALLS}))
def test_a_call_with_no_arguments_still_has_a_card_that_keeps_the_rules(m, tool, how):  # noqa: F811
    req = hold(m, tool, {})
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": tool, "args": {}, "kind": how}})
    req = m.store.get_request(req.id)
    text, markup, _full = laid(m, req)
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == [], telegram.visible(text)


# ---------------------------------------------------------------------------------------------
# a card that cannot be built
# ---------------------------------------------------------------------------------------------

BAD = ("Could not be shown: no 'Repository' line in the 'I would merge' block; the content of the 'I would merge' block has "
       "no label ('Summary:')")


def usable(text, markup, *, approve):
    """What every card he is sent keeps when the layout could not be made: it opens with what it is, says it in words, has
    its approve and Skip buttons, and none of the check's own words, no identifier and no JSON."""
    shown = telegram.visible(text)
    assert cardspec.check_words(text) == [] and "Could not be shown" not in shown, shown
    assert not re.search(r"\bblock\b|\blabel\b|\bheading\b", shown), shown
    assert not cardids.find(shown) and SHA not in shown and "{" not in shown, shown
    assert shown.split("\n")[0].strip() and len(shown.split()) >= 3, shown
    if approve is None:
        assert labels(markup) == ["Edit", "Skip"]
        return
    assert approve in labels(markup) and "Skip" in labels(markup), labels(markup)
    by = {b["text"]: b["callback_data"] for row in markup for b in row}
    assert re.fullmatch(r"ask:\d+:(?:yes|draft|w_\w+)", by[approve])


def unbuildable(monkeypatch):
    """No builder can lay a card out: each one's card breaks a rule."""
    def broken(data, where="telegram", *, req=None):
        return BAD, [], ""
    monkeypatch.setattr(cardspec, "task_card", broken)
    monkeypatch.setattr(cardspec, "email_card", lambda data, where="telegram", *, req=None: (BAD, []))


@pytest.mark.parametrize("tool,args,how,phrase,button,words", CALLS, ids=[f"{c[3]}-{c[0]}-{c[2]}" for c in CALLS])
def test_an_approval_no_builder_can_lay_out_says_its_call_and_can_be_approved(m, monkeypatch, caplog, tool, args,  # noqa: F811
                                                                              how, phrase, button, words):
    req = hold(m, tool, args)
    m.store.set_state(req.id, "pending", status={"confirm": {"tool": tool, "args": dict(args), "kind": how}})
    req = m.store.get_request(req.id)
    name = askcard.action_verb(req, held=True)
    unbuildable(monkeypatch)
    with caplog.at_level(logging.WARNING):
        text, markup, _files = cardspec.checked(m, req, BAD, [], None)
    usable(text, markup, approve=name)
    lines = telegram.visible(text).split("\n")
    assert lines[0].startswith("Approval needed: ") and lines[2].startswith("↩ ")
    assert any(x.startswith("What: ") for x in lines)
    # The reasons are in the log.
    assert any("card refused: " in r.message and "header" in r.message for r in caplog.records)
    # The other channels get the same words.
    assert cardspec.check_words(cardspec.checked(m, req, BAD, None, None, where="imessage")[0]) == []


def test_the_stand_in_for_the_merge_says_which_pull_request(m, monkeypatch):  # noqa: F811
    req = hold(m, MERGE, MERGE_ARGS)
    unbuildable(monkeypatch)
    text, markup, _files = cardspec.checked(m, req, BAD, [], None)
    shown = telegram.visible(text)
    assert shown.split("\n")[0] == "Approval needed: Merge pull request 41 into example/trail-map"
    assert ("What: Merge a pull request\nRepository: example/trail-map\nPull request: Number 41\nMethod: Squash") in shown
    assert labels(markup) == ["Merge", "Edit", "Skip"]


@pytest.mark.parametrize("ch", channels.CHANNELS.values(), ids=lambda c: c.key)
def test_a_held_message_names_its_channel_from_the_one_table(m, monkeypatch, ch):  # noqa: F811
    """The header and the On line, on the card and on its stand-in: an entry changed in the table changes both."""
    told = dataclasses.replace(ch, title="Send word by lantern to {who}", **({"on": "lantern"} if channels.is_chat(ch) else {}))
    monkeypatch.setitem(channels.CHANNELS, ch.key, told)
    if ch.key == "email":
        monkeypatch.setattr(channels, "EMAIL", told)
    call = {"email": ("mcp__mail__send_email", MAILARGS), "form": ("mcp__mail__send_email", MAILARGS)}.get(ch.key) or (
        outcomes.SEND_TOOL, {"to": "Dana Reyes", "surface": ch.key, "text": "Eight on Saturday."})
    if ch.key == "form":
        assert ch.title == channels.EMAIL.title         # answered by email: the call is an email's
        return
    req = hold(m, *call)
    text, markup, _full = laid(m, req)
    card = telegram.visible(text)
    assert card.startswith("Approval needed: Send word by lantern to "), card
    unbuildable(monkeypatch)
    stand_in = telegram.visible(cardspec.checked(m, req, BAD, [], None)[0])
    assert stand_in.startswith("Approval needed: Send word by lantern to "), stand_in
    for shown in (card, stand_in):
        assert ("On: lantern" in shown.split("\n")) == channels.is_chat(ch), shown


def test_no_builder_of_approvals_writes_a_channels_name():
    """No string in the builder names a channel; its words are the table's."""
    names = {c.word for c in channels.CHANNELS.values() if c.word[:1].isupper() or c.word == "WhatsApp"} | {"iMessage"}
    said = [n.value for n in ast.walk(ast.parse(inspect.getsource(approvalcard))) if isinstance(n, ast.Constant)
            and isinstance(n.value, str)]
    docs = {ast.get_docstring(n, clean=False) for n in ast.walk(ast.parse(inspect.getsource(approvalcard)))
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    assert [s for s in said if s not in docs and any(w in s for w in names)] == []


HOLDING = [k for k in cardspec.SPECS if cardspec.SPECS[k]["buttons"] != "none"]


@pytest.mark.parametrize("kind", HOLDING)
def test_every_kind_that_asks_him_something_can_be_answered_when_it_cannot_be_built(m, monkeypatch, kind):  # noqa: F811
    req = hold(m, "mcp__crm__crm_create_note", {"title": "Call", "body": "Dana will call back."})
    unbuildable(monkeypatch)
    monkeypatch.setattr(cardspec, "kind_of", lambda r: kind)
    monkeypatch.setattr(cardspec, "reply_of", lambda *a: None)
    came = [[{"text": "Create", "callback_data": f"ask:{req.id}:yes"}]]
    text, markup, _files = cardspec.checked(
        m, req, f"Which day suits the crew?\nThe record is {RECORD}.\n{BAD}", came, None, kind=kind)
    # With no offer record, a suggestion has no derived write; its words-first controls remain usable.
    usable(text, markup, approve=None if kind in ("suggestion", "email offer") else "Create")


def test_the_words_of_a_message_are_never_left_out_of_the_stand_in(m, monkeypatch):  # noqa: F811
    """A line with an identifier in it is said without the identifier, never dropped: he would approve words he never saw."""
    req = hold(m, "mcp__host__telegram_send", {"chat": "Lakeside crew", "text": f"The booking {RECORD} is at eight."})
    unbuildable(monkeypatch)
    text, markup, _files = cardspec.checked(m, req, BAD, [], None)
    usable(text, markup, approve="Send")
    shown = telegram.visible(text)
    assert "Chat: Lakeside crew" in shown or "Lakeside crew" in shown.split("\n")[0]
    assert "The booking " in shown and " is at eight." in shown


def test_the_words_of_a_comment_with_an_identifier_in_them_are_on_its_card(m):  # noqa: F811
    req = hold(m, "mcp__github__add_issue_comment", {"owner": "example", "repo": "trail-map", "issue_number": 7,
                                                      "body": f"The booking {RECORD} is at eight."})
    text, markup, _full = laid(m, req)
    shown = telegram.visible(text)
    assert "Body: The booking " in shown and " is at eight." in shown and RECORD not in shown
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == []


def test_a_call_that_cannot_even_be_read_still_has_its_button(m, monkeypatch):  # noqa: F811
    req = hold(m, MERGE, MERGE_ARGS)

    def fails(*a, **k):
        raise ValueError("unreadable")
    unbuildable(monkeypatch)
    for where, name in ((approvalcard, "data"), (approvalcard, "came_from"), (heldcall, "call_said"),
                        (heldcall, "title_of")):
        monkeypatch.setattr(where, name, fails)
    text, markup, _files = cardspec.checked(m, req, BAD, [], None)
    usable(text, markup, approve="Merge")


# ---------------------------------------------------------------------------------------------
# the check's own words
# ---------------------------------------------------------------------------------------------

def test_the_checks_own_words_are_refused_on_every_kind_of_card():
    for kind in cardspec.SPECS:
        if kind != cardspec.ANSWER:
            assert cardspec.SHOWN_CHECK in cardspec.validate(kind, f"A card\n\n{BAD}", None, []), kind
    # A person's own words that quote one, and a part that could not be read, are not the check's.
    assert cardspec.check_words("Summary: Fixes the card that said no 'Repository' line in the 'I would merge' block") == []
    assert cardspec.check_words("Could not be shown: the original email (it was not read when the work started)") == []


def _said_by(fn):
    """Every sentence a function of the check can put in its list of problems, "x" for each value in it."""
    out = set()
    for node in ast.walk(ast.parse(inspect.getsource(fn))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "out" and node.args):
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            out.add(arg.value)
        elif isinstance(arg, ast.JoinedStr):
            out.add("".join(str(v.value) if isinstance(v, ast.Constant) else "x" for v in arg.values))
    return out


def test_every_sentence_the_check_can_say_is_known_as_its_own():
    said = set()
    for fn in (cardspec.validate, cardspec._email_sections, cardspec._block, cardspec._email_buttons, cardspec._task_problems,
               cardspec._task_block_problems, cardspec._against_record):
        said |= _said_by(fn)
    said |= {re.sub(r"\{[^{}]*\}", "x", t) for table in (cardspec.TASK_RULES, cardspec.REPLY_RULES, cardspec.RECORD_RULES)
             for t in table.values()}
    assert len(said) > 60
    missed = [s for s in sorted(said) if not cardspec.check_words(f"Could not be shown: {s}")]
    assert missed == []


def test_no_card_is_sent_with_the_checks_own_words(tmp_path, monkeypatch):
    """The path he gets a card by (manager.send_to_approver), with every builder failing."""
    m, channel = _manager(tmp_path, monkeypatch)
    req = hold(m, MERGE, MERGE_ARGS)
    unbuildable(monkeypatch)
    monkeypatch.setattr(askcard, "render_card", lambda *a, **k: (BAD, [], "", []))
    asyncio.run(m.send_to_approver(BAD, kind="approval", ask=req.id))
    sent = [(str(c[1]), dict(c[3] or {})) for c in channel.sent if (c[3] or {}).get("ask_request_id")]
    assert sent
    for text, meta in sent:
        assert cardspec.check_words(text) == [] and "Could not be shown" not in telegram.visible(text)
    assert any("Merge" in labels(meta.get("telegram_buttons")) for _t, meta in sent)
