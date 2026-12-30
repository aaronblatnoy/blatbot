"""Every suggested task in one format, defined once (gate/cardspec.py task_card, email_card, validate).

The owner, 2026-12-19, shown a card for an email the assistant had answered first: "So I think this is perfect. I want
this to be a 'generic' format for things that aren't just emails though. The top is in bold the action (my one gripe
is I'd like for this to say 'Suggested task: {do X action}') each time. Then the stimulus, the original email, the
action, etc etc etc." Then, of the template: the original's header lines "should be its own header lines as opposed to
a hard From / To / Date / Subject"; of the steps: "you can honestly cut that section"; of the work: "Soften the
language for the actual work, like 'Finished work' with 'I would submit' or 'I would draft'"; and "Things should
honestly be labelled. Bare text doesn't make a huge amount of sense."

Made-up people, clubs, courses, repositories and systems only; nothing is read from a real connection and nothing is
sent anywhere."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, cardrules, cardspec, cardtemplates, originals, readycard, replydraft,
                                writekinds)
from inkbox_claude.gate.writekinds import WOULD
from tests.test_card_names import fix_request
from tests.test_prepare import manager  # noqa: F401

B0, B1 = telegram.BOLD
WHEN = "2026-12-18T22:21:00+00:00"


def visible(text):
    return telegram.visible(text)


# ---------------------------------------------------------------------------------------------
# one record per kind of work product (the brief's table), each with the original it rests on
# ---------------------------------------------------------------------------------------------

def _chat():
    return cardspec.original_of("telegram", {"detail": "Lakeside crew", "when": WHEN},
                                originals.original("chat", "Can someone post the regatta times?"),
                                {"from": "Sam Ortiz", "when": WHEN})


KINDS = {
    "message": {
        "kind": "ready", "rid": 9, "actions": ["Answer Sam Ortiz about the regatta times"],
        "source": "Sam Ortiz · Telegram · 5:21 PM", "rests_on": True, "original": None, "done": True,
        "steps": ["Read Sam Ortiz's message", "Wrote the reply"],
        "product": {"heading": WOULD["message"], "lines": [("To", "Lakeside crew"), ("On", "Telegram")],
                    "body": "Saturday heats start at 8 AM."},
        "writes": [{"label": "Send", "data": "ask:9:yes", "own": True}]},
    "code change": {
        "kind": "ready", "rid": 13, "actions": ["Merge the legend fix in example/trail-map"],
        "source": "Dana Reyes · review request · 5:21 PM", "rests_on": True, "done": True,
        "original": {"kind": "pull request", "lines": [("Repository", "example/trail-map"),
                                                       ("Pull request", "Fix the legend colors"), ("By", "Dana Reyes")],
                     "body": "Please review the legend fix.", "link": ""},
        "steps": ["Read the pull request", "Checked the tests"],
        "product": {"heading": WOULD["merge"], "lines": [("Repository", "example/trail-map"),
                                                         ("Pull request", "Fix the legend colors")],
                    "body": "Swaps the legend's two colors; the tests pass."},
        "writes": [{"label": "Merge", "data": "ask:13:yes", "own": True}]},
    "document": {
        "kind": "ready", "rid": 14, "actions": ["Save the Q3 vendor list to the team library"],
        "source": "Vendor review · meeting note · 3:00 PM", "rests_on": True, "done": True,
        "original": {"kind": "meeting note", "lines": [("Meeting", "Vendor review"), ("With", "Sam Ortiz")],
                     "body": "Next steps:\n- Send Sam the Q3 vendor list", "link": ""},
        "steps": ["Read the note", "Made the list"],
        "product": {"heading": WOULD["save"], "lines": [("To", "Sam Ortiz"), ("On", "the team library")],
                    "items": ["File: Q3 vendor list.xlsx"]},
        "writes": [{"label": "Save to team library", "data": "ask:14:yes", "own": True}]},
    "school": {
        "kind": "school", "rid": 12, "actions": ["Submit Lab 3 report for Biology 101"],
        "source": "Biology 101 · due Mon 12/21 11:59 PM", "rests_on": True, "done": True,
        "original": {"kind": "assignment", "lines": [("Course", "Biology 101"), ("Assignment", "Lab 3 report"),
                                                     ("Due", "Mon 12/21 11:59 PM")],
                     "body": "Write up the enzyme lab in two pages.", "link": ""},
        "steps": ["Read the directions and the rubric for Lab 3 report"],
        "product": {"heading": WOULD["submit"], "lines": [("Course", "Biology 101"), ("Assignment", "Lab 3 report"),
                                                          ("On", "the course site")],
                    "items": ["File: Lab 3 report.pdf (2 pages)"]},
        "writes": [{"label": "Submit", "data": "ask:12:yes", "own": True}]},
    "calendar event": {
        "kind": "ready", "rid": 15, "actions": ["Add a call with Jordan Lee on Tuesday"],
        "source": "Jordan Lee · contact form · 5:21 PM", "rests_on": True, "done": True,
        "original": {"kind": "form", "lines": [("From", "Jordan Lee <jordan@example.org>"),
                                               ("To", "Lakeside Rowing site"), ("Date", "Fri, Dec 18, 5:21 PM")],
                     "body": "Could we meet Tuesday at 4 to talk about the spring schedule?", "link": ""},
        "steps": ["Read the message", "Found Tuesday 4 PM free"],
        "product": {"heading": WOULD["create"], "lines": [("Event", "Spring schedule with Jordan Lee"),
                                                          ("When", "Tue 12/22 4:00 PM"), ("Guests", "Jordan Lee")]},
        "writes": [{"label": "Create", "data": "ask:15:yes", "own": True}]},
    "record change": {
        "kind": "fix", "rid": 16, "actions": ["Restart ledger-api on Example Deploys"],
        "source": "Example Deploys · application stopped · 5:21 PM", "rests_on": True, "done": True,
        "original": {"kind": "alert", "lines": [("System", "Example Deploys"),
                                                ("What failed", "ledger-api · application stopped")],
                     "body": "ledger-api exited after the last deploy.", "link": ""},
        "steps": ["Read what Example Deploys reported about ledger-api"],
        "product": {"heading": WOULD["change"], "lines": [("Record", "ledger-api")],
                    "items": ["Found: it ran out of memory", "Memory limit: 512 MB → 1 GB"]},
        "writes": [{"label": "Restart", "data": "ask:16:yes", "own": True}]},
}
KINDS["message"]["original"] = None          # filled per test (needs the registry), see _data


def _data(name):
    data = {k: (list(v) if isinstance(v, list) else v) for k, v in KINDS[name].items()}
    if name == "message":
        data["original"] = _chat()
    return data


@pytest.mark.parametrize("name", list(KINDS))
def test_every_kind_of_work_product_is_laid_out_in_the_one_order_and_passes_the_check(name):
    data = _data(name)
    text, markup, full = cardspec.task_card(data)
    lines = visible(text).split("\n")
    head = lines[0]
    assert head.startswith("Suggested task: ") and cardrules.header_problem(head) == ""
    assert text.startswith(B0 + head + B1)
    assert lines[2].startswith("↩ ")
    spec = cardspec.ORIGINALS[data["original"]["kind"]]
    o = lines.index(cardspec.ORIGINAL_OPENING + spec["thing"])
    p = lines.index(data["product"]["heading"])
    assert 2 < o < p
    # The original's own header lines, in its kind's order, right under its heading; then its words, labelled.
    names = [ln.split(":", 1)[0] for ln in lines[o + 1:lines.index("", o)]]
    if spec.get("talk"):                    # a chat has none: who, when and their words (the owner, 2026-12-24)
        assert lines[o + 1].startswith("Sam Ortiz, ") and lines[o + 1].endswith("M: Can someone post the regatta times?")
    else:
        assert names == [n for n in spec["headers"] if n in names] and set(spec["must"]) <= set(names)
        assert lines[lines.index("", o) + 1].startswith(spec["words"] + ":")
    # No steps on the card at rest; the buttons name the writes, then Edit and Skip.
    assert cardspec.WHAT_I_DID not in lines and cardspec.WHAT_I_WOULD_DO not in lines and full == ""
    assert [b["text"] for row in markup for b in row][-2:] == ["Edit", "Skip"]
    assert cardspec.validate(data["kind"], text, markup, [], task=data) == []


def test_the_original_of_each_kind_has_its_own_header_lines(monkeypatch):
    chat = _chat()
    assert chat["kind"] == "chat" and chat["lines"] == [] and chat["channel"] == "telegram"
    assert [(who, words) for who, _when, words in chat["talk"]] == [("Sam Ortiz", "Can someone post the regatta times?")]
    monkeypatch.setattr(cardspec, "_system_of", lambda source: "Lakeside Rowing site")   # the form's own name
    form = cardspec.original_of("", {"from": "Jordan Lee", "from_address": "jordan@example.org", "when": WHEN},
                                {"kind": "original", "of": "item", "text": "Could we meet Tuesday?",
                                 "email": {"from": [["Jordan Lee", "jordan@example.org"]], "to": [], "date": WHEN,
                                           "subject": "", "body": "Could we meet Tuesday?"}}, {})
    assert form["kind"] == "form" and [n for n, _ in form["lines"]][:2] == ["From", "To"]
    assert dict(form["lines"])["To"] == "Lakeside Rowing site"
    note = cardspec.original_of("meetings", {"title": "Vendor review", "when": WHEN},
                                originals.original("note", "Meeting: Vendor review\n\nNext steps:\n- Send the list"),
                                {"attendees": ["Sam Ortiz"]})
    assert note["kind"] == "meeting note" and dict(note["lines"])["Meeting"] == "Vendor review"
    assert note["body"].startswith("Next steps:")
    assignment = cardspec.original_of("coursework", {"title": "Lab 3", "course_name": "Biology 101"},
                                      originals.original("assignment", "Assignment: Lab 3\n\nWrite two pages."), {})
    assert assignment["kind"] == "assignment" and assignment["body"] == "Write two pages."
    assert [n for n, _ in assignment["lines"]][:2] == ["Course", "Assignment"]
    # The table is one place: every kind's required lines are among its own, and only an email has a Subject.
    for kind, spec in cardspec.ORIGINALS.items():
        assert set(spec["must"]) <= set(spec["headers"]) and bool(spec["words"]) != bool(spec.get("talk"))
        assert ("Subject" in spec["headers"]) is (kind == "email")


def test_the_phrase_over_the_work_is_the_write_tables_one_per_kind():
    assert WOULD == {"reply": "I would reply", "message": "I would send", "submit": "I would submit",
                     "merge": "I would merge", "save": "I would save", "share": "I would share",
                     "create": "I would add", "change": "I would change", "post": "I would post",
                     "delete": "I would delete", "pay": "I would pay", "start": "I would start",
                     "archive": "I would archive", "label": "I would label", "mark_read": "I would mark it read",
                     "run": "I would run"}
    assert cardspec.REPLY_HEADING == WOULD["reply"]
    assert set(cardspec.PRODUCTS) <= set(WOULD.values())


# ---------------------------------------------------------------------------------------------
# a card that breaks a rule is refused (and, at the one place cards go, built again from its record)
# ---------------------------------------------------------------------------------------------

def _drop_block(text, heading):
    parts = text.split("\n\n")
    at = next(i for i, p in enumerate(parts) if visible(p).split("\n")[0] == heading)
    end = at + 1
    while end < len(parts) and not visible(parts[end]).startswith((cardspec.ORIGINAL_OPENING, "I would")):
        end += 1
    return "\n\n".join(parts[:at] + parts[end:])


@pytest.mark.parametrize("name", list(KINDS))
def test_the_same_card_with_a_required_section_removed_is_refused(name):
    data = _data(name)
    text, markup, _ = cardspec.task_card(data)
    thing = cardspec.ORIGINAL_OPENING + cardspec.ORIGINALS[data["original"]["kind"]]["thing"]
    no_original = _drop_block(text, thing)
    assert cardspec.task_rule("no original") in cardspec.validate(data["kind"], no_original, markup, [], task=data)
    no_product = _drop_block(text, data["product"]["heading"])
    assert cardspec.task_rule("no product") in cardspec.validate(data["kind"], no_product, markup, [], task=data)


BROKEN = [
    ("an older header", lambda t: t.replace(B0 + "Suggested task: ", B0, 1),
     "the header is not 'Suggested task: ' and the action"),
    ("the steps at rest", lambda t: t + "\n\n" + B0 + cardspec.WHAT_I_DID + B1 + "\n1. Read Sam Ortiz's message",
     "a steps section ('What I did') on the card at rest"),
    ("bare words", lambda t: t.replace(B0 + "Message:" + B1 + " Saturday", "Saturday", 1), "has no label"),
    ("a note with no label", lambda t: t + "\n\n" + replydraft.NOT_CHECKED, "a note with no 'Note:' label"),
    ("free text between blocks", lambda t: t.replace("\n\n" + B0 + "Original", "\n\nSome words.\n\n" + B0
                                                     + "Original", 1), "free text between blocks"),
    ("a wrong header line", lambda t: t.replace(B0 + "Original message" + B1, B0 + "Original message" + B1 + "\n" + B0
                                                + "Subject:" + B1 + " Times", 1),
     "a 'Subject' line in the 'Original message' block"),
]


@pytest.mark.parametrize("name,breaks,rule", BROKEN, ids=[b[0] for b in BROKEN])
def test_the_check_names_each_broken_rule_of_a_suggested_task(name, breaks, rule):
    data = _data("message")
    text, markup, _ = cardspec.task_card(data)
    assert cardspec.validate("ready", text, markup, [], task=data) == []
    problems = cardspec.validate("ready", breaks(text), markup, [], task=data)
    assert any(rule in p for p in problems), (name, problems)


def test_a_card_missing_its_original_is_built_again_from_its_record_at_the_one_place_cards_go(manager, caplog):
    req, _sent = fix_request(manager)
    req = manager.store.get_request(req.id)
    text, markup, _full, _ = askcard.render_card("", req.id, "telegram", req=req, manager=manager)
    assert "Original alert" in visible(text)
    broken = _drop_block(text, "Original alert")
    with caplog.at_level(logging.WARNING):
        sent, buttons, kept = cardspec.checked(manager, req, broken, markup, [])
    assert "Original alert" in visible(sent) and sent == text
    assert any("broke its rules" in r.message for r in caplog.records)
    assert cardspec.kind_of(req) == "fix"
    assert cardspec.validate("fix", sent, buttons, [], task=cardspec.task_data(manager, req, "fix")) == []


def test_nothing_is_ever_attached_as_a_text_file(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    data = _data("code change")
    text, markup, _ = cardspec.task_card(data)
    txt = originals.folder() / "r13" / "Original pull request.txt"
    txt.parent.mkdir(parents=True, exist_ok=True)
    txt.write_text("x", encoding="utf-8")
    assert any("a text file attached" in p for p in cardspec.validate("ready", text, markup, [str(txt)], task=data))
    _text, _buttons, kept = cardspec.checked(None, None, text, markup, [str(txt)], kind="ready")
    assert kept == []


# ---------------------------------------------------------------------------------------------
# which cards are suggested tasks, and which keep their own header
# ---------------------------------------------------------------------------------------------

def test_a_card_for_something_he_asked_for_keeps_its_own_header(monkeypatch):
    for kind in ("question", "access", "start", "result", "notice", "card", "email own", "email own result",
                 "email result"):
        assert "task sections" not in cardspec.SPECS[kind]["rules"]
        assert "Suggested task header" not in cardspec.SPECS[kind]["rules"]
    # An approval has the same sections under its own header (the owner, 2026-12-24), never a suggested task's.
    held, suggested = cardspec.SPECS["held"], cardspec.SPECS["ready"]
    assert held["rules"] == suggested["rules"]
    assert [s["name"] for s in held["sections"]] == [s["name"] for s in suggested["sections"]]
    assert (held["sections"][0]["starts"], suggested["sections"][0]["starts"]) == ("Approval needed: ", "Suggested task: ")
    # Work done first for his own email (he asked: gate/mailwork.py) is not a suggested task; a result keeps its own.
    req = SimpleNamespace(id=4, state="pending", status={"prepare": {readycard.MARK: {"ref": "mail:x"},
                                                                     "item": {"key": "mail:x"}, "task": "Do it"},
                                                         "feed_source": "mail"})
    monkeypatch.setattr(readycard, "own_email", lambda r: True)
    assert readycard.suggested_task(req) is False
    monkeypatch.setattr(readycard, "own_email", lambda r: False)
    assert readycard.suggested_task(req) is True
    got = readycard.fields(req, {readycard.READY: {"header": "The notes summary is ready", "source": "Notes",
                                                   "plan": ["Read the notes", "Wrote the summary"]}}, task=False)
    assert got["header"] == "The notes summary is ready"


def test_every_suggested_task_header_opens_with_its_fixed_words_and_keeps_the_header_rule():
    for title, want in (("Reply to Dana Lee about the vendor rating", "Reply to Dana Lee about the vendor rating"),
                        ("Lab 3 for Biology 101 is ready to submit", "Submit Lab 3 for Biology 101"),
                        ("Reply to Nora Vance is ready", "Reply to Nora Vance"),
                        ("Your study plan for the exam is ready", "Review your study plan for the exam")):
        head = cardtemplates.task_header(title)
        assert head == "Suggested task: " + want and cardrules.header_problem(head) == ""
    # A title that cannot keep the rule is never sent as it is: the header names the work plainly.
    assert cardtemplates.task_header("Vendor") == "Suggested task: Review Vendor" or \
        cardtemplates.task_header("Vendor") == "Suggested task: " + cardtemplates.TASK_FALLBACK
    assert cardrules.header_problem("Suggested task: the vendor list") == "its action does not open with a verb"


# ---------------------------------------------------------------------------------------------
# the reply card he called perfect: the same, but for the owner's own changes
# ---------------------------------------------------------------------------------------------

ORIGINAL_PART = """↩ Riley Park · email · 5:21 PM

Original email
From: Riley Park <riley@example.net>
To: Lakeside Rowing <rowing@example.net>
Date: Fri, Dec 18, 5:21 PM
Subject: Club

Message:
Hi, can you change my title on the club website from captain to commodore?

Thanks,
Riley"""
CHANGE_BLOCK = """What: Change Riley Park's title on the club site
Riley Park's title on the club site: Captain → Commodore"""
REPLY_BLOCK = """From: rowing@example.net
To: Riley Park <riley@example.net>
Subject: Re: Club

Message:
Hi Riley,

Done: your title now reads Commodore.

Best,
Alex"""
# The two cards of an email that needs a reply and work: each one task, named by its header.
WORK_CARD = ("Suggested task: Change Riley Park's title on the club site\n\n" + ORIGINAL_PART
             + "\n\nI would change\n\n" + CHANGE_BLOCK)
REPLY_CARD = ("Suggested task: Reply to Riley Park about the club site title\n\n" + ORIGINAL_PART
              + "\n\nI would reply\n" + REPLY_BLOCK)
RILEY = {"id": "m1", "from": "Riley Park <riley@example.net>", "to": "Lakeside Rowing <rowing@example.net>",
         "date": "Fri, 18 Dec 2026 17:21:00 -0500", "subject": "Club",
         "body": "Hi, can you change my title on the club website from captain to commodore?\n\nThanks,\nRiley"}
RILEY_REPLY = {"to": ["Riley Park <riley@example.net>"], "cc": [], "subject": "Re: Club",
               "body": "Hi Riley,\n\nDone: your title now reads Commodore.\n\nBest,\nAlex"}


def _riley():
    return {"kind": "email ready", "rid": 7, "header": "", "actions": ["Reply to Riley Park about the club site title"],
            "source": "Riley Park · email · 5:21 PM",
            "original": originals.card_message(originals.email_of(RILEY)), "link": "",
            "response": replydraft.as_message(RILEY_REPLY, frm="rowing@example.net"),
            "steps": ["Read Riley Park's email", "Wrote the reply"], "notes": [], "will_do": [],
            "writes": [{"label": "Send", "data": "ask:7:yes"}, {"label": "Draft", "data": "ask:7:draft"}]}


CHANGE = [["Change Riley Park's title on the club site",
           cardspec.change_line("Riley Park's title on the club site", "Captain", "Commodore")]]


def _riley_work():
    msg = originals.card_message(originals.email_of(RILEY))
    from inkbox_claude.gate import emailcard
    return {"kind": "ready", "rid": 8, "actions": ["Change Riley Park's title on the club site"],
            "source": "Riley Park · email · 5:21 PM", "rests_on": True, "done": True, "steps": [], "product": None,
            "original": {"kind": "email", "lines": [(n, v) for n, v in emailcard.header_lines(msg)], "body": RILEY["body"],
                         "link": ""},
            "will_do": CHANGE, "notes": [], "writes": [{"label": "Change title", "data": "ask:8:yes", "kind": "change"}]}


def _reply_facts():
    return {"label": cardspec.ORIGINAL, "from": "Riley Park", "to": "Lakeside Rowing", "when": RILEY["date"],
            "original": RILEY["body"], "response": dict(RILEY_REPLY), "bundled": False}


def test_a_reply_and_the_work_it_goes_with_are_two_cards_of_one_task_each():
    text, markup = cardspec.email_card(_riley())
    assert visible(text) == REPLY_CARD
    assert [b["text"] for row in markup for b in row] == ["Send", "Draft", "Edit", "Skip"]
    assert cardspec.validate("email ready", text, markup, []) == []
    # The reply rules hold: its whole reply and its original, or the card is refused.
    assert cardspec.reply_problems("email ready", text, _reply_facts()) == []
    assert cardspec.validate("email ready", text, markup, [], reply=_reply_facts()) == []
    lines = visible(text).split("\n")
    at = cardspec._response_heading(lines)
    short = "\n".join(lines[:at + 1] + [ln for ln in lines[at + 1:] if "Commodore." not in ln and "Hi Riley" not in ln])
    assert cardspec.REPLY_RULES["draft words"] in cardspec.reply_problems("email ready", short, _reply_facts())
    gone = "\n".join(ln for ln in lines if not ln.startswith(("Hi, can you", "Thanks,", "Riley")) or ln == "Riley")
    assert cardspec.reply_problems("email ready", gone, _reply_facts())
    # Once sent, the reply's heading says so.
    after = cardspec.settled(text, "sent", "Sent to Riley Park.")
    assert cardspec.SENT in visible(after).split("\n") and cardspec.validate("email settled", after, None, []) == []
    data = _riley_work()
    work, work_markup, _ = cardspec.task_card(data)
    assert visible(work) == WORK_CARD
    assert [b["text"] for row in work_markup for b in row] == ["Change title", "Edit", "Skip"]
    assert cardspec.validate("ready", work, work_markup, [], task=data) == []


def test_a_builder_given_a_second_task_never_shows_it_and_the_check_refuses_one():
    # Handed the reply and the work at once, the card is the reply alone.
    both = _riley()
    both.update(will_do=CHANGE, writes=[{"label": "Change title", "data": "ask:8:yes"}] + both["writes"])
    assert visible(cardspec.email_card(both)[0]) == REPLY_CARD
    data = _data("message")
    data.update(product=None, will_do=[["Post the times on the club site"], ["Pin the post"]],
                writes=[{"label": "Post", "data": "ask:10:yes", "kind": "post"}])
    task_text, task_markup, _ = cardspec.task_card(data)
    assert [h for h, _l, _r in cardspec.blocks_of(task_text)] == ["I would post"] and "Pin" not in visible(task_text)
    assert cardspec.validate("ready", task_text, task_markup, [], task=data) == []
    for heading in ("I would also", "I would send"):
        second = task_text + "\n\n" + B0 + heading + B1 + "\nWhat: Pin the post"
        assert cardspec.task_rule("one task") in cardspec.validate("ready", second, task_markup, [], task=data)
    added = task_markup + [[{"text": "Pin", "callback_data": "ask:11:yes"}]]
    assert cardspec.task_rule("one task") in cardspec.validate("ready", task_text, added, [], task=data)


# ---------------------------------------------------------------------------------------------
# an offer whose work is not done, one that rests on nothing, a long original, several offers
# ---------------------------------------------------------------------------------------------

OFFER = {"kind": "suggestion", "rid": 17, "actions": ["Prep for your 2pm with Dana Reyes"],
         "source": "Dana Reyes · invite · 2:00 PM", "rests_on": True,
         "original": {"kind": "event", "lines": [("Event", "Quarterly review"), ("When", "Fri 12/18 2:00 PM"),
                                                 ("With", "Dana Reyes")], "body": "", "link": ""},
         "done": False, "steps": ["Read the last three emails with Dana Reyes",
                                  "Write a one-page brief and keep it in your drafts"],
         "writes": [{"label": "Draft", "data": "ask:17:draft", "own": True}],
         "more": "Prep a one-page brief for the 2pm with Dana Reyes; send nothing"}


def test_an_offer_whose_work_is_not_done_has_no_work_product_and_its_steps_behind_more():
    text, markup, full = cardspec.task_card(dict(OFFER))
    shown = visible(text)
    assert not any(shown.count(p) for p in WOULD.values())
    assert cardspec.WHAT_I_WOULD_DO not in shown
    assert [b["text"] for row in markup for b in row] == ["Draft", "Edit", "Skip", "More"]
    opened = visible(full)
    assert f"{cardspec.WHAT_I_WOULD_DO}\n1. Read the last three emails" in opened and "Runs: Prep a one-page" in opened
    assert cardspec.validate("suggestion", text, markup, [], task=dict(OFFER)) == []


def test_a_suggestion_that_rests_on_nothing_has_no_original_and_says_what_set_it_off():
    goal = {"kind": "suggestion", "rid": 18, "actions": ["Keep your inbox under twenty unread by 6pm"],
            "source": "A standing goal I would keep for you", "rests_on": False, "original": None, "done": False,
            "steps": ["Take on the standing goal: under twenty unread emails by 6pm"],
            "writes": [{"label": "Take on", "data": "ask:18:yes", "own": True}], "edit": False,
            "more": "under twenty unread emails by 6pm"}
    text, markup, _ = cardspec.task_card(goal)
    lines = visible(text).split("\n")
    assert lines[0] == "Suggested task: Keep your inbox under twenty unread by 6pm"
    assert lines[2] == "↩ A standing goal I would keep for you"
    assert not any(ln.startswith(cardspec.ORIGINAL_OPENING) for ln in lines)
    assert cardspec.validate("suggestion", text, markup, [], task=goal) == []
    # The same through the offer path: a proposed standing goal, kept with no fields.
    req = SimpleNamespace(id=21, summary="Goal proposal: Keep your inbox small", original_message="Under twenty unread",
                          status={"goal_proposal": 3, askcard.OFFER_TITLE: "Keep your inbox under twenty unread",
                                  askcard.OFFER_WHY: "Your inbox grew all week"})
    rest, buttons, _full, _ = askcard.offer_card("", 21, "telegram", req=req)
    assert visible(rest).split("\n")[0] == "Suggested task: Keep your inbox under twenty unread"
    assert [b["text"] for row in buttons for b in row][:2] == ["Take on", "Skip"]


def test_a_long_original_is_whole_and_gives_its_link():
    paragraphs = [f"Paragraph {i}. The vendor list for region {i} has forty rows and three owners." for i in range(120)]
    data = _data("code change")
    data["original"] = dict(data["original"], body="\n\n".join(paragraphs), link="https://example.org/pr/7")
    text, markup, _ = cardspec.task_card(data)
    shown = visible(text)
    # Every paragraph, none cut; it goes on over several messages (cardspec.continued), each one Telegram takes.
    assert "Open the pull request" in shown and "…" not in shown and all(p in shown for p in paragraphs)
    assert cardspec.validate("ready", text, markup, [], task=data) == [cardspec.TOO_LONG]
    parts = cardspec.continued(text)
    assert len(parts) > 1 and all(len(telegram.visible(p)) <= telegram.CARD_FIT for p in parts)


def test_several_offers_on_one_card_are_refused():
    first, second = dict(OFFER), dict(OFFER, rid=17, actions=["Draft the agenda for the board call"],
                                       source="Board call · invite · 4:00 PM")
    rows = [[{"text": "Draft: Prep for your 2pm", "callback_data": "ask:17:o0"}],
            [{"text": "Draft: The board agenda", "callback_data": "ask:17:o1"}]]
    text, markup, _ = cardspec.offers_card([first, second], 17, rows=rows)
    heads = [ln for ln in visible(text).split("\n") if ln.startswith("Suggested task: ")]
    assert heads == ["Suggested task: Prep for your 2pm with Dana Reyes",
                     "Suggested task: Draft the agenda for the board call"]
    # Cards like this one, sent before 2026-12-23, are still read; the check lets no new one out.
    assert cardspec.task_rule("one task") in cardspec.validate("offers", text, markup, [])
