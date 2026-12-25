"""An approval laid out as a suggested task is, under its own header, with an Edit that changes what his yes carries out.

The owner, 2026-12-24: "for the approvals use the same format as for suggested, but obv the header would be differen.t"
and "i would also like an edit button fro approvals." So the card that asks him to approve a held write is built by the one
builder of task cards (cardspec.task_card) from its record (gate/approvalcard.py), held to that kind's rules at the one
place cards are sent (cardspec.checked), and his words after Edit change the held call itself (gate/heldedit.py): the card
is laid out again with the change, and his yes carries out the changed call, never the one before it.

Made-up people, addresses, chats, repositories and connections only; no model is called and nothing is sent anywhere."""
from __future__ import annotations

import asyncio
import json
import re
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.console import api
from inkbox_claude.gate import (approvalcard, askcard, cardrules, cardspec, cardtemplates, codework, editanswer, heldedit,
                                outcomes, prepare, sendpress)
from inkbox_claude.gate import executor as gate_executor
from inkbox_claude.gate.executor import Executor
from tests.test_askcard import OWNER_TG, cards, tap_of  # noqa: F401
from tests.test_card_answer_event import m, settle_tasks  # noqa: F401
from tests.test_prepare import make_request, manager  # noqa: F401

B0, B1 = telegram.BOLD
MAIL = "mcp__example-mail__send_email"
CALENDAR = "mcp__example-google__manage_event"
EMAIL = {"to": ["Dana Reyes <dana@example.org>"], "subject": "Spring regatta schedule",
         "body": "Hi Dana,\n\nThe heats start at 8 AM on Saturday.\n\nBest,\nAlex", "user_google_email": "alex@example.org"}
EVENT = {"action": "create", "summary": "Dock repair", "start_time": "2026-12-28T15:00:00-05:00",
         "end_time": "2026-12-28T16:00:00-05:00", "location": "North dock", "attendees": ["Sam Ortiz <sam@example.org>"],
         "description": "Bring the spare cleats."}
FOUR = {
    "email": (MAIL, EMAIL, "Send", "I would send", "Approval needed: Email Dana Reyes about Spring regatta schedule"),
    "message": ("mcp__host__telegram_send", {"chat": "Lakeside crew", "text": "Heats start at 8 AM on Saturday."}, "Send",
                "I would send", "Approval needed: Send a Telegram message to Lakeside crew"),
    "merge": (codework.MERGE_TOOL, {"pr": "https://github.com/example/trail-map/pull/41", "repo": "example/trail-map",
                                    "summary": "Fixes the legend colors on the trail map"}, "Merge", "I would merge",
              "Approval needed: Merge pull request 41 into example/trail-map"),
    "event": (CALENDAR, EVENT, "Create", "I would add",
              "Approval needed: Invite Sam Ortiz to Dock repair on Mon 12/28"),
}


def hold(m, tool, args, **status):  # noqa: F811
    """A write of the owner's own request held for his yes, its card in his chat as it was sent."""
    req, _ = m.store.create_request_once(
        chat_id="owner", sender=f"telegram:{OWNER_TG}", sender_name="Alex Gray", mode="telegram", subject="",
        original_message="Let the crew know about Saturday", summary="Tell the crew about Saturday", scopes=["web"],
        prompt="Let the crew know about Saturday", state="pending",
        task_id=m.store.create_task("Saturday", [])["id"], bypass_dedupe=True)
    m.store.set_state(req.id, "pending", status={"confirm": {
        "tool": tool, "args": dict(args), "kind": "send" if "send" in tool else "write"}, **status})
    req = m.store.get_request(req.id)
    text, markup, full = laid(m, req)
    meta = {"ask_request_id": req.id, "telegram_buttons": markup, "card_for": f"#{req.id}",
            "card_hash": askcard.card_hash(req)}
    row = m.store.add_outbox(f"tg:{OWNER_TG}", f"tg:{OWNER_TG}", "telegram", text, meta, "approval")
    m.store.set_outbox_state(row, "sent", provider_message_id=f"tg:{OWNER_TG}:55")
    return req


def laid(m, req):  # noqa: F811
    text = asyncio.run(askcard.held_card(m, req, approvalcard.call_of(req)))
    rest, markup, full, _follow = askcard.render_card(text, req.id, "telegram", req=req, manager=m)
    return rest, markup, full


def labels(markup):
    return [b["text"] for row in markup or [] for b in row]


def answers(monkeypatch, *replies):
    """The one model turn an edit takes, answered by the test; what it was asked is kept."""
    asked = []

    async def ask(system, prompt):
        asked.append(prompt)
        got = replies[min(len(asked), len(replies)) - 1]
        return got if isinstance(got, str) else json.dumps(got)
    monkeypatch.setattr(prepare, "ask_model", ask)
    return asked


def edit(m, req, words):  # noqa: F811
    return asyncio.run(m.decide_request(req.id, "edit", actor="owner", source="telegram card", note=words))


def press(m, req, choice="yes"):  # noqa: F811
    async def go():
        out = await askcard.tap(m, tap_of(req.id, choice))
        await settle_tasks()
        return out
    return asyncio.run(go())


# ---------------------------------------------------------------------------------------------
# the layout
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", list(FOUR))
def test_each_approval_is_laid_out_as_a_suggested_task_under_its_own_header(m, name):  # noqa: F811
    tool, args, button, phrase, header = FOUR[name]
    req = hold(m, tool, args)
    text, markup, _full = laid(m, req)
    lines = telegram.visible(text).split("\n")
    assert lines[0] == header and text.startswith(B0 + header + B1) and cardrules.header_problem(header) == ""
    assert lines[2].startswith("↩ You · Telegram · ")
    # The suggested card's order: the header, what set it off, the original, the work under the write's own phrase.
    o, w = lines.index("Original message"), lines.index(phrase)
    assert 2 < o < w
    # Said on Telegram, so it reads as a chat does: who, when and their words, never an email's From / To / Date block.
    assert re.fullmatch(r"You, \d+:\d\d [AP]M: Let the crew know about Saturday", lines[o + 1]) and not lines[o + 2]
    assert labels(markup) == [button, "Edit", "Skip"]
    data = cardspec.task_data(m, req, "held")
    assert cardspec.kind_of(req) == "held" and cardspec.validate("held", text, markup, [], task=data) == []
    # The one place cards go sends it as it is; iMessage gets the same parts in the same order as plain text.
    assert cardspec.checked(m, req, text, markup, None)[0] == text
    plain, none = askcard.deliverable(asyncio.run(askcard.held_card(m, req, approvalcard.call_of(req))), req.id,
                                      "imessage", req=req, manager=m)
    assert none is None and plain.split("\n")[0] == header
    assert plain.index("Original message") < plain.index(phrase) and cardspec.validate("held", plain, None, [], task=data) == []


def test_the_work_is_whole_and_every_piece_is_labelled(m):  # noqa: F811
    shown = {n: telegram.visible(laid(m, hold(m, t, a))[0]) for n, (t, a, *_rest) in FOUR.items()}
    assert ("I would send\nFrom: alex@example.org\nTo: Dana Reyes <dana@example.org>\nSubject: Spring regatta schedule\n\n"
            "Message:\nHi Dana,\n\nThe heats start at 8 AM on Saturday.\n\nBest,\nAlex") in shown["email"]
    assert "I would send\nTo: Lakeside crew\nOn: Telegram\n\nMessage: Heats start at 8 AM on Saturday." in shown["message"]
    assert "Repository: example/trail-map\nPull request: Number 41\n\nSummary: Fixes the legend colors" in shown["merge"]
    assert ("Event: Dock repair\nWhen: Mon 12/28 3:00 PM → 4:00 PM ET\nWhere: North dock\nGuests: Sam Ortiz <sam@example.org>\n\n"
            "Description: Bring the spare cleats.") in shown["event"]


def test_a_long_approval_goes_on_whole_with_its_buttons_on_the_last_message(m):  # noqa: F811
    body = "Hi Dana,\n\n" + "\n\n".join(f"Heat {n} starts at the north dock, and the crews line up by lane." for n in range(90))
    text, _markup, _full = laid(m, hold(m, MAIL, {**EMAIL, "body": body}))
    parts = cardspec.continued(text)
    assert len(parts) > 1 and "Heat 89 starts" in telegram.visible(parts[-1])
    assert " ".join(" ".join(telegram.visible(p) for p in parts).split()) == " ".join(telegram.visible(text).split())


def test_the_same_card_answers_an_arriving_email_with_the_email_as_its_original(manager):  # noqa: F811
    req, _ = make_request(manager)
    status = dict(req.status)
    status["prepare"] = {**status["prepare"], "email": {
        "key": status["prepare"]["item"]["key"], "from": "Dana Reyes <dana@example.org>", "to": "Alex Gray <alex@example.org>",
        "when": "2026-12-18T17:24:00+00:00", "subject": "Heats", "body": "When do the heats start?"}}
    status["confirm"] = {"tool": MAIL, "args": {**EMAIL, "subject": "Re: Heats"}, "prepared": True, "kind": "send"}
    manager.store.set_state(req.id, "pending", status=status)
    req = manager.store.get_request(req.id)
    text, markup, _full = laid(manager, req)
    shown = telegram.visible(text)
    assert shown.startswith("Approval needed: Reply to Dana Reyes about Heats\n\n↩ Dana Reyes · email · ")
    assert "Original email\nFrom: Dana Reyes <dana@example.org>\nTo: Alex Gray <alex@example.org>\nDate: " in shown
    assert "Message: When do the heats start?" in shown and shown.index("Original email") < shown.index("I would reply")
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(manager, req, "held")) == []


# ---------------------------------------------------------------------------------------------
# the check
# ---------------------------------------------------------------------------------------------

BROKEN = [
    ("the old layout", lambda t: f"{B0}Telegram Lakeside crew — Heats start at 8 AM on Saturday.{B1}\n\n↩ Tell the crew · 3:08 PM",
     "the header is not 'Approval needed: ' and the action"),
    ("a suggested task's header", lambda t: t.replace("Approval needed: ", "Suggested task: ", 1),
     "the header is not 'Approval needed: ' and the action"),
    ("no source line", lambda t: t.replace("↩ ", "", 1), "no source line"),
    ("no original", lambda t: t.replace(B0 + "Original message" + B1, "", 1), "no 'Original ...' block"),
    ("bare words", lambda t: t.replace(B0 + "Message:" + B1 + " Heats", "Heats", 1), "has no label"),
    ("no work", lambda t: t[:t.index(B0 + "I would send")], "what its write would do is not under its own phrase"),
    ("a quoted block", lambda t: t + telegram.BLOCK[0] + "words" + telegram.BLOCK[1], "a quoted block"),
]


@pytest.mark.parametrize("name,breaks,rule", BROKEN, ids=[b[0] for b in BROKEN])
def test_an_approval_that_breaks_the_layout_is_refused_and_built_again(m, name, breaks, rule):  # noqa: F811
    tool, args, *_ = FOUR["message"]
    req = hold(m, tool, args)
    text, markup, _full = laid(m, req)
    data = cardspec.task_data(m, req, "held")
    broken = breaks(text)
    assert any(rule in p for p in cardspec.validate("held", broken, markup, [], task=data)), cardspec.validate(
        "held", broken, markup, [], task=data)
    sent, buttons, _files = cardspec.checked(m, req, broken, markup, None)
    assert sent == text and labels(buttons) == labels(markup)


def test_the_approval_header_stands_on_no_other_kind_of_card():
    head = "Approval needed: Email Dana Reyes about the heats"
    card = f"{B0}{head}{B1}\n\n↩ Dana Reyes · email · 5:21 PM"
    for kind in ("suggestion", "ready", "email ready", "question", "result", "card"):
        assert any("an approval's header" in p for p in cardspec.validate(kind, card, None, []))
    assert cardrules.header_problem("Approval needed: the heats") == "its action does not open with a verb"
    assert cardrules.header_problem("Approval needed: ")
    assert cardtemplates.task_header("Press Log in", kind="approval") == "Approval needed: Press Log in"
    assert cardtemplates.task_header("Press release for Dana") == "Suggested task: Review Press release for Dana"


def test_buttons_with_yes_no_or_approve_are_refused(m):  # noqa: F811
    req = hold(m, *FOUR["message"][:2])
    text, _markup, _full = laid(m, req)
    old = [[{"text": t, "callback_data": f"ask:{req.id}:{c}"} for t, c in (("Approve", "yes"), ("Reject", "no"))]]
    problems = cardspec.validate("held", text, old, [], task=cardspec.task_data(m, req, "held"))
    assert "a Yes, No, Approve, Reject or Allow button" in problems and cardspec.task_rule("edit skip") in problems


def test_always_allow_is_behind_more():
    row = [[{"text": t, "callback_data": f"ask:7:{c}"} for t, c in (("Send", "yes"), ("Edit", "edit"), ("Skip", "no"),
                                                                   ("Always allow", "always"))]]
    rest, full, behind = askcard.at_rest(row, "the card", "", 7)
    assert labels(rest) == ["Send", "Edit", "Skip", "More"] and full == "the card"
    assert labels(behind) == ["Send", "Edit", "Skip", "Always allow", "Hide"]
    assert askcard.at_rest(row[0:0] + [row[0][:3]], "the card", "", 7) == ([row[0][:3]], "", [])


# ---------------------------------------------------------------------------------------------
# which approvals have Edit
# ---------------------------------------------------------------------------------------------

NOTHING_TO_EDIT = [
    ("mcp__playwright__browser_click", {"element": "Log in button", "ref": "e4"}),
    ("mcp__host__mac_shell", {"command": "ls ~/Downloads", "what": "List the downloads folder"}),
    (CALENDAR, {"action": "delete", "event_id": "ev81kd02ms", "summary": "Dock repair"}),
    ("mcp__example-mail__modify_gmail_message_labels", {"message_id": "19ab", "add_label_ids": ["TRASH"]}),
    ("mcp__example-deploy__restart", {}),
]


@pytest.mark.parametrize("tool,args", NOTHING_TO_EDIT, ids=["browser step", "command", "deletion", "mailbox", "bare call"])
def test_a_call_with_no_content_to_change_has_no_edit(m, tool, args):  # noqa: F811
    req = hold(m, tool, args)
    text, markup, _full = laid(m, req)
    assert "Edit" not in labels(markup) and labels(markup)[1] == "Skip"
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == []


# ---------------------------------------------------------------------------------------------
# Edit, end to end
# ---------------------------------------------------------------------------------------------

def test_edit_changes_the_held_write_and_the_approve_carries_out_the_edited_content(m, monkeypatch):  # noqa: F811
    asked = answers(monkeypatch, {"changes": {"start_time": "2026-12-28T16:00:00-05:00", "end_time": "2026-12-28T17:00:00-05:00"}})
    m.send_to_approver = AsyncMock()
    req = hold(m, CALENDAR, EVENT)
    assert press(m, req, "edit")["result"] == "editing"          # the same question, hung off the card, as a suggestion's
    assert m.send_to_approver.call_args.args[0] == editanswer.QUESTION
    out = edit(m, m.store.get_request(req.id), "make it an hour later")
    assert out["ok"] and out["state"] == "pending" and "make it an hour later" in asked[0]
    fresh = m.store.get_request(req.id)
    want = {**EVENT, "start_time": "2026-12-28T16:00:00-05:00", "end_time": "2026-12-28T17:00:00-05:00"}
    assert fresh.state == "pending" and fresh.status["confirm"]["args"] == want
    # The same message, laid out again with the change, still waiting; one short line on it answers him.
    chat, message, text = m.calls["edits"][-1]
    shown = telegram.visible(text)
    assert (chat, message) == (OWNER_TG, "55") and "When: Mon 12/28 4:00 PM → 5:00 PM ET" in shown
    assert "Note: Your change: make it an hour later" in shown
    row = m.store.newest_card(req.id)
    assert row["text"] == text and json.loads(row["meta_json"])["card_hash"] == askcard.card_hash(fresh)
    assert m.send_to_approver.call_args.args[0] == heldedit.CHANGED
    assert m.send_to_approver.call_args.kwargs["extra_meta"] == {"telegram_reply_to": "55"}
    assert m.calls["perform"] == []                               # nothing went out by the edit
    assert press(m, req)["result"] == "approved"
    assert [(t, a) for t, a, _at in m.calls["perform"]] == [(CALENDAR, want)]


def paused(m, tool, args):  # noqa: F811
    return hold(m, tool, args, deferred={"id": "call-1", "name": tool, "input": dict(args), "kind": "send",
                                         "session_id": "sess-1"})


def resume(m, req, monkeypatch, args, tool_id="call-1"):  # noqa: F811
    """The paused run goes on: its session makes its held call again, as it made it, through the run's own hook."""
    from tests.test_schedule_executor import ScriptedQuery
    monkeypatch.setenv("GATE_NATIVE_DEFER", "1")
    scripted = ScriptedQuery([{"closing_texts": ["Done."]}])
    monkeypatch.setattr(gate_executor, "query", scripted)
    asyncio.run(Executor(mcp_server=None, cwd="/tmp", manager=m).run(req, from_owner=True))
    hook = scripted.captured_options.hooks["PreToolUse"][0].hooks[0]
    return asyncio.run(hook({"tool_name": MAIL, "tool_input": dict(args)}, tool_id, None))["hookSpecificOutput"]


def test_a_paused_runs_email_goes_out_as_edited_and_only_on_a_press_of_the_edited_card(m, monkeypatch):  # noqa: F811
    changed = "Hi Dana,\n\nThe heats start at 9 AM on Saturday.\n\nBest,\nAlex"
    answers(monkeypatch, {"changes": {"body": changed}})
    m.send_to_approver = AsyncMock()
    req = paused(m, MAIL, EMAIL)
    sendpress.record(m.store, req, surface=sendpress.TELEGRAM_CARD)          # a press of the card before the edit
    assert edit(m, req, "9 AM, not 8")["ok"]
    fresh = m.store.get_request(req.id)
    want = {**EMAIL, "body": changed}
    assert fresh.status["confirm"]["args"] == want == fresh.status["deferred"]["input"]
    assert fresh.status["deferred"][heldedit.ASKED] == EMAIL
    yes = {**fresh.status, "deferred_decision": {"id": "call-1", "allow": True}}
    m.store.set_state(req.id, "approved", status=yes)
    # The earlier press was for the unchanged email: it lets nothing go.
    assert resume(m, m.store.get_request(req.id), monkeypatch, EMAIL)["permissionDecision"] == "deny"
    sendpress.record(m.store, m.store.get_request(req.id), surface=sendpress.TELEGRAM_CARD)
    got = resume(m, m.store.get_request(req.id), monkeypatch, EMAIL)
    assert got["permissionDecision"] == "allow" and "9 AM on Saturday" in got["updatedInput"]["body"]
    assert got["updatedInput"]["to"] == EMAIL["to"] and "9 AM" in got["additionalContext"]


def test_a_call_nobody_changed_resumes_exactly_as_it_was():
    deferred = {"id": "c", "name": MAIL, "input": EMAIL}
    assert heldedit.resumed(deferred, dict(EMAIL)) == EMAIL and heldedit.resumed(deferred, {**EMAIL, "body": "x"}) is None
    allow = {"hookSpecificOutput": {"permissionDecision": "allow"}}
    assert heldedit.told_run(allow, EMAIL, EMAIL) is allow


def test_a_change_the_call_cannot_carry_never_leaves_the_old_call_to_be_approved(m, monkeypatch):  # noqa: F811
    answers(monkeypatch, {"cannot": "the owner wants a phone call instead"})
    req = hold(m, MAIL, EMAIL)
    assert edit(m, req, "call them instead")["ok"]
    fresh = m.store.get_request(req.id)
    assert fresh.state == "pending" and "confirm" not in fresh.status and "call them instead" in fresh.prompt
    m.send_approval_text.assert_awaited()                         # the work is asked again with his words
    m.execute = AsyncMock()
    asyncio.run(m.decide_request(req.id, "yes", actor="owner", source="telegram card"))
    assert m.calls["perform"] == []                               # his yes starts the work anew, never the old email


HAVE = {"to": ["Dana Reyes <dana@example.org>"], "cc": [], "subject": "Heats", "body": "Hi Dana", "start_time":
        "2026-12-28T15:00:00-05:00", "count": 3}
REFUSED = [
    ({}, "no field was changed"), ({"tool": "x"}, "not a field"), ({"body": ["x"]}, "must stay a str"),
    ({"body": " "}, "cannot be empty"), ({"start_time": "tomorrow at four"}, "must stay a date and time"),
    ({"cc": ["lee@example.net"]}, "neither on the action nor in the owner's words"), ({"count": True}, "must stay a int"),
    ({"subject": "Heats"}, "nothing changed"),
]


@pytest.mark.parametrize("changes,why", REFUSED, ids=[w for _c, w in REFUSED])
def test_code_refuses_a_change_it_cannot_check(changes, why):
    assert any(why in p for p in heldedit.problems(HAVE, changes, "make it better"))
    assert heldedit.problems(HAVE, {"cc": ["sam@example.org"], "body": "Hello Dana"}, "copy sam@example.org, say hello") == []


def test_an_answer_that_does_not_hold_is_asked_once_more_then_dropped():
    said = []

    async def ask(system, prompt):
        said.append(prompt)
        return json.dumps({"changes": {"to": ["lee@example.net"]}})
    assert asyncio.run(heldedit.revise(MAIL, EMAIL, "send it to Lee", {"kind": "email"}, ask=ask)) is None
    assert len(said) == heldedit.TRIES and "could not be used" in said[1]


def test_a_held_message_to_someone_else_is_the_same_card_and_goes_as_edited(m, monkeypatch):  # noqa: F811
    answers(monkeypatch, {"changes": {"text": "The north trail is closed until Monday."}})
    m.send_to_approver, m.send = AsyncMock(), AsyncMock()
    origin = hold(m, *FOUR["message"][:2])
    req = asyncio.run(m.hold_message(origin, "telegram:4242", "The north trail is closed.", "telegram",
                                     {"contact": {"name": "Sam Ortiz"}}))
    req = m.store.get_request(req.id)
    text, markup, _full = laid(m, req)
    assert telegram.visible(text).startswith("Approval needed: Send a Telegram message to Sam Ortiz\n")
    assert labels(markup) == ["Send", "Edit", "Skip"] and cardspec.kind_of(req) == "held"
    assert cardspec.validate("held", text, markup, [], task=cardspec.task_data(m, req, "held")) == []
    before = askcard.card_hash(req)
    assert edit(m, req, "until Monday")["ok"]
    assert askcard.card_hash(m.store.get_request(req.id)) != before          # the card before it can no longer be tapped
    asyncio.run(m.decide_request(req.id, "yes", actor="owner", source="telegram card"))
    assert m.send.call_args.args[:2] == ("telegram:4242", "The north trail is closed until Monday.")


def test_an_edit_from_the_console_leaves_the_card_waiting_with_the_change(m, monkeypatch):  # noqa: F811
    answers(monkeypatch, {"changes": {"text": "Heats start at 9 AM on Saturday."}})
    m.send_to_approver = AsyncMock()
    req = hold(m, *FOUR["message"][:2])
    # The console hands his words to the same Decide step a tap reaches (gate/cardanswer.py).
    out = asyncio.run(m.decide_request(req.id, "edit", actor="owner", source="console", note="9, not 8"))
    assert out["ok"]
    asyncio.run(askcard.console_settle(m, req.id, "edit", "9, not 8", 0.0))
    assert "Heats start at 9 AM" in telegram.visible(m.calls["edits"][-1][2]) and "Changed: " not in m.calls["edits"][-1][2]
    m.send_to_approver.assert_not_awaited()                       # he is looking at it: no line answers him
    card = asyncio.run(api._card(m, m.store.get_request(req.id)))
    assert card["headline"] == FOUR["message"][4] and [b["does"] for b in card["buttons"]][:3] == ["yes", "edit", "skip"]
    assert any("Heats start at 9 AM" in part for part in card["words"])


def test_a_card_waiting_from_before_is_laid_out_again_in_the_new_layout_and_still_answers(m):  # noqa: F811
    req = hold(m, CALENDAR, EVENT)
    row = m.store.newest_card(req.id)
    m.store.set_outbox_text(int(row["id"]), f"{B0}Invite Sam Ortiz to Dock repair{B1}\n\n↩ Let the crew know · 3:08 PM")
    laid_ = asyncio.run(askcard.rerender(m, req.id))
    assert laid_["text"].startswith("Approval needed: Invite Sam Ortiz") and "I would add" in laid_["text"]
    assert labels(laid_["buttons"]) == ["Create", "Edit", "Skip"]
    assert press(m, req)["result"] == "approved" and m.calls["perform"][0][:2] == (CALENDAR, EVENT)
