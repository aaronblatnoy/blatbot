"""Golden text of every card kind that comes from an arriving item, and the rules behind them.

The owner, 2026-12-17, about the cards his assistant sends him: "i always need to have the original email", "that
should be a structured thing. attach the full email, attach the draft, etc.", "instead of yes, no, edit, have it say
the kinds of writes that are going to be performed", and "also please have it render nicely". So each card below is
pinned whole, as he reads it: header, source line, the original's opening, the draft, the plan, one line per
attachment, then its buttons, which name the writes a tap performs. Made-up people, companies and text only; nothing
is read from a real connection and nothing is sent."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (arrive, askcard, cardrules, cardspec, originals, prepare, readycard, replydraft,
                                suggestions as sg, writekinds)

EMAIL = ("From: Dana Lee <dana@example.com>\nTo: Sam Ortiz <sam@example.com>\nDate: Tue, 8 Dec 2026 12:05:00 -0500\n"
         "Subject: Re: Vendor rating\n\nHi Sam,\n\nCould we rate vendors in the tracker? A one-page scope would help "
         "before Friday.\n\nThanks,\nDana")
WHEN = "2026-12-08T17:05:00+00:00"
DANA_ROW = {"id": "m-1", "from": "Dana Lee <dana@example.com>", "to": "Sam Ortiz <sam@example.com>",
            "cc": "Ann Cole <ann@example.com>", "date": "Tue, 8 Dec 2026 12:05:00 -0500", "subject": "Re: Vendor rating",
            "body": "Hi Sam,\n\nCould we rate vendors in the tracker? A one-page scope would help before Friday.\n\n"
                    "Thanks,\nDana"}


def dana_original():
    """Dana's email as code reads it: its own fields (from, to, cc, date, subject, body), never parsed from prose."""
    return originals.email_original(originals.email_of(DANA_ROW), [], title="Re: Vendor rating", when=WHEN)
REPLY = "Hi Dana,\n\nYes, a rating fits as one more column in the tracker. The one-page scope is attached.\n\nBest,\nSam"
PROPOSAL = json.dumps({"draft": "Hi Priya,\n\nThanks for sending the Q3 numbers. We will check the revenue line and "
                                "come back by Thursday.\n\nBest,\nSam"})
DEAL_ITEM = {"key": "deal_tasks:t-9:abc", "title": "Fw: Q3 numbers", "when": "2026-12-08T15:00:00+00:00",
             "from": "Harbor Freight", "task_kind": "reply", "verb": "Draft reply", "deal_slug": "harbor",
             "mail_vendor": "outlook", "mail_link": "https://mail.example.com/?id=1", "mail_subject": "Fw: Q3 numbers",
             "proposal": PROPOSAL, "direct": True}


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    originals._CACHE.clear()
    monkeypatch.setattr(writekinds, "can_open_draft_pr", lambda: False)
    yield
    originals._CACHE.clear()


def shown(text: str) -> str:
    return telegram.visible(text)


def labels(markup) -> list:
    return [[b["text"] for b in row] for row in markup or []]


def deal_reader(to: str = "lee@example.com"):
    async def reader(tool, args):
        if tool.endswith("__deal_emails"):
            assert args == {"deal": "harbor", "limit": 20}
            return json.dumps({"emails": [
                {"subject": "Re: Something else", "from": "Ann Cole <ann@example.com>", "body": "Not this one."},
                {"subject": "Fw: Q3 numbers", "from": {"name": "Priya Shah", "email": "priya@example.com"},
                 "to": [{"name": "Lee Park", "email": to}], "date": "2026-12-08T15:00:00+00:00",
                 "mailbox": "Lee Park", "body": "Hi Lee,\n\nForwarding the Q3 numbers for the Harbor deal. Can you "
                                                "confirm the revenue line by Thursday?\n\nPriya"}]})
        raise AssertionError(f"not read: {tool}")
    return reader


# ---------------------------------------------------------------------------------------------
# the goldens
# ---------------------------------------------------------------------------------------------

RESPONSE = {"to": ["Dana Lee <dana@example.com>"], "cc": [], "subject": "Re: Vendor rating", "body": REPLY}


def email_offer():
    orig = dana_original()
    # The response is in the offer (gate/replydraft.py) and attached as the draft reply, as with_attachments builds it.
    draft = originals.draft(REPLY, email=replydraft.as_message(RESPONSE, frm=[["Sam Ortiz", "sam@example.com"]]))
    offer = sg.structured({
        "title": "Reply to Dana Lee about Vendor rating", "text": "Dana asked for a scope.",
        "task": "Draft a reply to Dana Lee with a one-page scope; send nothing.", "why": "Dana asked",
        "refs": ["mail:example-google:m-1"], "kind": "reply", "writes": ["send"], "needs": "yes",
        "plan": ["Read the email from Dana Lee", "Draft the reply to Dana Lee with a one-page scope",
                 "Show you the draft here; nothing is sent without your yes"],
        "sources": [{"source": "mail", "from": "Dana Lee", "when": WHEN, "subject": "Re: Vendor rating"}],
        "response": RESPONSE, "attachments": originals.stored([orig, draft], "golden-offer")})
    return sg.offer_record(offer)


EMAIL_OFFER = """Reply to Dana Lee about Vendor rating

↩ Dana Lee · email · Tue 12/8 12:05 PM

Original email
From: Dana Lee <dana@example.com>
To: Sam Ortiz <sam@example.com>
Cc: Ann Cole <ann@example.com>
Date: Tue, Dec 8, 12:05 PM
Subject: Re: Vendor rating

Hi Sam,

Could we rate vendors in the tracker? A one-page scope would help before Friday.

Thanks,
Dana

What I would do
1. Read the email from Dana Lee
2. Draft the reply to Dana Lee with a one-page scope
3. Show you the draft here; nothing is sent without your yes

Draft reply
From: Sam Ortiz <sam@example.com>
To: Dana Lee <dana@example.com>
Subject: Re: Vendor rating

Hi Dana,

Yes, a rating fits as one more column in the tracker. The one-page scope is attached.

Best,
Sam"""


def test_golden_email_offer_card():
    # A card about an email (gate/cardspec.py): both emails labelled, every part shown, so no More, and no file.
    rest, markup, full, _ = askcard.suggestion_card(email_offer(), 41, "telegram")
    assert shown(rest) == EMAIL_OFFER
    assert labels(markup) == [["Draft", "Edit", "Skip"]]
    assert [b["callback_data"] for b in markup[0]] == ["ask:41:yes", "ask:41:edit", "ask:41:no"]
    assert askcard.card_problems(rest, markup) == [] and full == ""
    assert cardspec.validate("email offer", rest, markup, []) == []


def ready_request(*, original=True):
    orig = originals.stored([dana_original()], "golden-ready")[0]
    confirm = {"tool": "mcp__example-google__send_gmail_message", "kind": "send", "prepared": True,
               "args": {"user_google_email": "sam@example.com", "thread_id": "t-1", "to": "Dana Lee <dana@example.com>",
                        "subject": "Re: Vendor rating", "body": REPLY},
               "ready": {"header": "Reply to Dana Lee about the vendor rating is ready",
                         "source": "Dana Lee · email · Tue 12/8 12:05 PM",
                         "plan": ["Read Dana Lee's email in your work mailbox",
                                  "Checked how vendors are kept in the tracker",
                                  "Wrote the reply with a one-page scope"],
                         "options": ["send", "draft"]}}
    prepared = {"item": {"key": "example-google:m-1", "title": "Re: Vendor rating",
                         "detail": "Dana Lee <dana@example.com>", "when": WHEN, replydraft.ITEM_KEY: RESPONSE},
                "kind": "reply", "task": "Reply to Dana", "arrive": {"ref": "mail:x", "offer": {}}}
    if original:
        prepared["original"] = orig
    return SimpleNamespace(id=52, state="pending", chat_id="x", summary="", original_message="", prompt="",
                           status={"feed_source": "mail", "confirm": confirm, "prepare": prepared}), confirm


EMAIL_READY = """Reply to Dana Lee about the vendor rating is ready

↩ Dana Lee · email · Tue 12/8 12:05 PM

Original email
From: Dana Lee <dana@example.com>
To: Sam Ortiz <sam@example.com>
Cc: Ann Cole <ann@example.com>
Date: Tue, Dec 8, 12:05 PM
Subject: Re: Vendor rating

Hi Sam,

Could we rate vendors in the tracker? A one-page scope would help before Friday.

Thanks,
Dana

What I did
1. Read Dana Lee's email in your work mailbox
2. Checked how vendors are kept in the tracker
3. Wrote the reply with a one-page scope

Draft reply
From: sam@example.com
To: Dana Lee <dana@example.com>
Subject: Re: Vendor rating

Hi Dana,

Yes, a rating fits as one more column in the tracker. The one-page scope is attached.

Best,
Sam

The sender could not be confirmed."""


def test_golden_email_ready_card(monkeypatch):
    monkeypatch.setattr(readycard, "can_draft", lambda req: True)
    req, confirm = ready_request()
    rest, markup, _full, _ = readycard.render(req, 52, "telegram")
    assert shown(rest) == EMAIL_READY
    assert labels(markup) == [["Send", "Draft", "Edit", "Skip"]]
    # The original and the draft are on the card: never sent again as text files (2026-12-18).
    assert readycard.attachments(req, confirm) == []
    assert cardspec.validate("email ready", rest, markup, []) == []
    # Both emails are laid out like emails: every header line, one blank line, the paragraphs as written; the draft
    # goes out from his account and has no Date.
    assert "Draft reply\nFrom: sam@example.com\nTo: Dana Lee <dana@example.com>\nSubject: Re: Vendor rating\n\nHi Dana," \
        in shown(rest)


def test_a_ready_card_about_an_email_whose_original_was_not_read_says_so():
    req, confirm = ready_request(original=False)
    rest, _ = readycard.card(req, confirm, "telegram")
    assert shown(rest).endswith("Could not be shown: the original email (it was not read when the work started)")
    assert "📎" not in shown(rest)


def deal_offer(monkeypatch, to="lee@example.com"):
    monkeypatch.setattr(originals, "owner_addresses", lambda store=None: {"sam@example.com"})
    asyncio.run(originals.read("deal_tasks", DEAL_ITEM, reader=deal_reader(to)))
    facts = sg.item_facts(None, "deal_tasks", DEAL_ITEM, ref="deal_tasks:t-9", content="")
    return facts


DEAL_REPLY = """Reply to Priya Shah about Q3 numbers

↩ Priya Shah · email in Lee Park's mailbox · Tue 12/8 10:00 AM

Original email
From: Priya Shah <priya@example.com>
To: Lee Park <lee@example.com>
Date: Tue, Dec 8, 10:00 AM
Subject: Fw: Q3 numbers

Hi Lee,

Forwarding the Q3 numbers for the Harbor deal. Can you confirm the revenue line by Thursday?

Priya

What I would do
1. Read the email from Priya Shah
2. Check the application's proposed reply against the email and improve it
3. Show you the draft here; nothing is sent without your yes

Draft reply
From: Lee Park <lee@example.com>
To: Priya Shah <priya@example.com>
Subject: Re: Q3 numbers

Hi Priya,

Thanks for sending the Q3 numbers. We will check the revenue line and come back by Thursday.

Best,
Sam"""


def test_golden_deal_team_reply_card_with_the_applications_proposed_draft(monkeypatch):
    facts = deal_offer(monkeypatch)
    # Whose mailbox: it is a colleague's, and the recipients name only the colleague; here the recipients are made
    # unknown so the card is made and says whose mailbox it is.
    facts.pop("to_owner", None)
    e = {"source": "deal_tasks", "item": DEAL_ITEM, "ref": "deal_tasks:t-9", "facts": facts, "verdict": {}}
    offer = sg.fit_offer("deal_tasks", DEAL_ITEM, facts, sg.plain_offer(e))
    asyncio.run(sg.with_attachments(SimpleNamespace(store=None), offer))
    rec = sg.offer_record(offer)
    rest, markup, _full, _ = askcard.suggestion_card(rec, 43, "telegram")
    assert shown(rest) == DEAL_REPLY
    assert labels(markup) == [["Draft", "Edit", "Skip"]]
    assert askcard.card_problems(rest, markup) == []
    assert '{"draft"' not in rest and "\\n" not in rest
    assert sg.card_files(offer) == []          # the card shows both emails: no text files (2026-12-18)
    assert "deal-team application's connected mailbox" in offer["task"]


def meeting_offer():
    item = {"key": "meetings:n-4", "title": "Harbor weekly", "when": "2026-12-08T19:00:00+00:00",
            "attendees": ["Sam Ortiz", "Dana Lee"], "link": "https://notes.example.com/n-4"}
    facts = {"source": "meetings", "from": "Dana Lee", "when": item["when"], "subject": "Harbor weekly",
             "attendees": ["Sam Ortiz", "Dana Lee"],
             "next_steps": ["Sam to send the buyer list to Dana by Friday", "Dana to book the site visit"]}
    orig = originals.note_original(None, "meetings", item, facts)
    offer = sg.structured({
        "title": "Send the buyer list to Dana Lee", "text": "Your next step from the Harbor weekly.",
        "task": "Build the buyer list from the Harbor deal notes and keep it as a file for Sam; send nothing.",
        "why": "A next step of yours", "refs": ["meetings:n-4"], "kind": "work", "writes": ["save", "send"],
        "plan": ["Read the Harbor weekly note and its next steps", "Build the buyer list from the Harbor deal notes",
                 "Keep it as a file and show it to you here"],
        "sources": [facts], "attachments": originals.stored([orig], "golden-note")})
    return sg.offer_record(offer)


MEETING = """Send the buyer list to Dana Lee

↩ Dana Lee · Tue 12/8 2:00 PM

Harbor weekly · Tue 12/8 2:00 PM
Meeting: Harbor weekly
When: 2026-12-08T19:00:00+00:00
Attendees: Sam Ortiz, Dana Lee

Next steps:
- Sam to send the buyer list to Dana by Friday
- Dana to book the site visit

Link: https://notes.example.com/n-4

1. Read the Harbor weekly note and its next steps
2. Build the buyer list from the Harbor deal notes
3. Keep it as a file and show it to you here"""


def test_golden_meeting_note_task_card():
    offer = meeting_offer()
    rest, markup, _full, _ = askcard.suggestion_card(offer, 44, "telegram")
    assert shown(rest) == MEETING
    assert sg.card_files(offer) == []          # the card's quote shows the note whole (2026-12-18)
    # Its writes are save and send: only the soft one is offered before the list exists.
    assert labels(markup) == [["Save", "Edit", "Skip", "More"]]


def assignment_request(tmp_path):
    pdf = tmp_path / "Memo 3 - Pricing.pdf"
    pdf.write_bytes(b"%PDF-1.4 a two-page memo")
    item = {"key": "coursework:a-7", "title": "Memo 3", "course_name": "Pricing Strategy", "source": "dropbox",
            "due_date": "2026-12-11T04:59:00+00:00", "instructions": "Write a two-page memo recommending a price for "
            "the new plan. Use the case data; cite every number."}
    orig = originals.stored([originals.assignment_original(item)], "golden-school")[0]
    confirm = {"tool": "mcp__brightspace__bs_submit_assignment", "kind": "write", "prepared": True,
               "args": {"course_id": "c-1", "assignment_id": "a-7", "file_paths": [str(pdf)], "confirm": True},
               "ready": {"header": "Memo 3 for Pricing Strategy is ready to submit", "source": "",
                         "plan": ["Read the directions and the rubric for Memo 3", "Wrote the memo from the case data"],
                         "options": ["submit"]}}
    prepared = {"item": item, "kind": "submit", "task": "Do Memo 3", "arrive": {"ref": "coursework:x", "offer": {}},
                "schoolwork": {"kind": "assignment", "key": "a-7"}, "original": orig}
    return SimpleNamespace(id=60, state="pending", chat_id="x", summary="", original_message="", prompt="",
                           status={"feed_source": "coursework", "confirm": confirm, "prepare": prepared}), confirm


ASSIGNMENT = """Memo 3 for Pricing Strategy is ready to submit

↩ Pricing Strategy · due Thu 12/10 11:59 PM

Pricing Strategy · Thu 12/10 11:59 PM
Assignment: Memo 3
Course: Pricing Strategy
Due: 2026-12-11T04:59:00+00:00

Write a two-page memo recommending a price for the new plan. Use the case data; cite every number.

1. Read the directions and the rubric for Memo 3
2. Wrote the memo from the case data
3. Made Memo 3 - Pricing.pdf

📎 Memo 3 - Pricing.pdf"""


def test_golden_assignment_card(tmp_path):
    req, confirm = assignment_request(tmp_path)
    rest, markup, _full, _ = readycard.render(req, 60, "telegram")
    assert shown(rest) == ASSIGNMENT
    assert labels(markup) == [["Submit", "Edit", "Skip"]]
    # The card's quote shows the directions whole, so they are not attached as well (2026-12-18).
    assert [os.path.basename(p) for p in readycard.attachments(req, confirm)] == ["Memo 3 - Pricing.pdf"]


RESULT = """Prep for your call with Dana Lee is ready

↩ Dana Lee · email · Tue 12/8 12:05 PM

Original email
From: Dana Lee <dana@example.com>
To: Sam Ortiz <sam@example.com>
Cc: Ann Cole <ann@example.com>
Date: Tue, Dec 8, 12:05 PM
Subject: Re: Vendor rating

Hi Sam,

Could we rate vendors in the tracker? A one-page scope would help before Friday.

Thanks,
Dana

What I did
1. Read your last five emails with Dana Lee
2. Wrote a one-page prep with three questions

Draft reply
From: Sam Ortiz <sam@example.com>
To: Dana Lee <dana@example.com>
Subject: Re: Vendor rating

Hi Dana,

Yes, a rating fits as one more column in the tracker. The one-page scope is attached.

Best,
Sam

Result
Dana runs vendor reviews. Ask about the rating scale, the owners and the due date."""


def test_golden_result_card():
    req, _ = ready_request()
    result = {"header": "Prep for your call with Dana Lee is ready", "source": "Dana Lee · email · Tue 12/8 12:05 PM",
              "plan": ["Read your last five emails with Dana Lee", "Wrote a one-page prep with three questions"],
              "result": "Dana runs vendor reviews. Ask about the rating scale, the owners and the due date."}
    text = readycard.result_text(req, result)
    assert shown(text) == RESULT
    assert cardspec.validate("email result", text, None, []) == []


# ---------------------------------------------------------------------------------------------
# the write table and the buttons
# ---------------------------------------------------------------------------------------------

def test_the_write_table():
    assert writekinds.LABELS == {"draft": "Draft", "send": "Send", "post": "Post", "merge": "Merge",
                                 "open_pr": "Open PR", "save": "Save", "create": "Create", "submit": "Submit",
                                 "delete": "Delete", "archive": "Archive", "label": "Label",
                                 "mark_read": "Mark read", "pay": "Pay", "start": "Start"}
    assert writekinds.SOFT == ("draft", "save")
    assert set(writekinds.HARD) == set(writekinds.KINDS) - {"draft", "save"}


@pytest.mark.parametrize("writes,draft_pr,want", [
    (["send"], False, ["draft"]), (["merge"], False, ["draft"]), (["merge"], True, ["open_pr"]),
    (["save", "send"], False, ["save"]), (["draft", "save"], False, ["draft", "save"]), ([], False, ["draft"]),
    (["submit"], False, ["draft"]), (["delete"], True, ["draft"])])
def test_an_offer_only_ever_offers_soft_writes(writes, draft_pr, want):
    assert writekinds.soft_actions(writes, draft_pr=draft_pr) == want


def test_an_offer_with_two_soft_writes_has_a_button_for_each_naming_its_write():
    rows = askcard.suggestion_buttons(9, can_run=True, more=False, actions=["draft", "save"])
    assert rows == [[{"text": "Draft", "callback_data": "ask:9:yes"}, {"text": "Save", "callback_data": "ask:9:w_save"},
                     {"text": "Edit", "callback_data": "ask:9:edit"}, {"text": "Skip", "callback_data": "ask:9:no"}]]
    assert askcard.parse_data("ask:9:w_save") == (9, "w_save")


def test_an_offer_that_needs_his_words_has_no_action():
    rows = askcard.suggestion_buttons(9, can_run=False, more=True)
    assert labels(rows) == [["Edit", "Skip", "More"]]


@pytest.mark.parametrize("tool,args,kind,want", [
    ("mcp__example-google__send_gmail_message", {}, "send", "Send"),
    ("mcp__example-google__draft_gmail_message", {}, "write", "Draft"),
    ("mcp__example-git__merge_pull_request", {}, "write", "Merge"),
    ("mcp__host__start_agent", {"brief": "x"}, "write", "Start"),
    ("mcp__example-crm__crm_delete_record", {}, "write", "Delete"),
    ("mcp__example-books__pay_invoice", {}, "write", "Pay"),
    ("mcp__example-crm__crm_create_task", {}, "write", "Create")])
def test_a_held_writes_button_is_its_writes_label(tool, args, kind, want):
    assert writekinds.button_label(writekinds.of_call(tool, args, kind), "Run") == want


def test_no_banned_word_is_ever_an_action_label():
    assert writekinds.button_label("", "Approve") == "Run"
    assert writekinds.button_label("", "Allow") == "Run"
    assert writekinds.button_label("", "Yes") == "Run"
    assert writekinds.button_label("", "Update") == "Update"


def test_card_problems_refuses_yes_or_no_on_a_write():
    markup = [[{"text": "Yes", "callback_data": "ask:3:yes"}, {"text": "No", "callback_data": "ask:3:no"}]]
    assert "yes or no on a write" in askcard.card_problems("Reply to Dana Lee about the rating", markup)


def test_every_tap_is_recorded_with_its_write():
    kept = {}

    class Store:
        def get_request(self, rid):
            return SimpleNamespace(status=kept)

        def put_status(self, rid, key, value):
            kept[key] = value
    writekinds.record_tap(Store(), 5, "draft", choice="yes")
    writekinds.record_tap(Store(), 5, "skip", choice="no")
    assert [(t["write"], t["choice"]) for t in kept[writekinds.TAPS]] == [("draft", "yes"), ("skip", "no")]
    offer = SimpleNamespace(status={"suggestion_id": 5, "offer": {"task": "t", "writes": ["send"], "kind": "reply"}})
    assert askcard.tap_write(offer, "yes") == "draft"
    assert askcard.tap_write(offer, "yes", "save") == "save"
    held = SimpleNamespace(status={"confirm": {"tool": "mcp__example-google__send_gmail_message", "kind": "send"}})
    assert askcard.tap_write(held, "yes") == "send" and askcard.tap_write(held, "draft") == "draft"
    access = SimpleNamespace(status={"access_request": {"write": {"action": "post"}}})
    assert askcard.tap_write(access, "yes") == "post"
    assert askcard.tap_write(SimpleNamespace(status={"access_request": {"scopes": ["x"]}}), "yes") == "allow"


def test_an_offer_tap_ends_the_run_at_its_write():
    assert "draft" in sg.END_AT and "send nothing" in sg.END_AT["draft"]
    assert sg.END_AT["open_pr"].startswith("End at a draft pull request")


def test_an_offers_writes_are_validated_and_default_by_kind():
    base = {"rests_on": [], "from": "", "asked": "", "thing": "request", "kind": "reply", "title": "Reply to Dana Lee "
            "about the rating", "would_do": "x", "plan": ["Read the email from Dana", "Draft the reply to Dana"],
            "task": "t", "why_now": "", "needs": "yes", "deadline": "", "more": ""}
    assert sg.validate({"suggestions": [base], "quiet_reason": ""}) == []
    assert sg.normalize(base)["writes"] == ["send"]
    bad = {**base, "writes": ["send", "launch"]}
    assert any("writes must be a list" in e for e in sg.validate({"suggestions": [bad], "quiet_reason": ""}))
    assert sg.normalize({**base, "writes": ["save"]})["writes"] == ["save"]


# ---------------------------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------------------------

def test_a_json_value_is_rendered_as_its_text():
    assert cardrules.plain_value(PROPOSAL).startswith("Hi Priya,\n\nThanks for sending")
    assert cardrules.plain_value('{"draft": "Hi Priya,\\n\\nThanks for sen') == "Hi Priya,\n\nThanks for sen"
    assert cardrules.plain_value("Line one\\nLine two") == "Line one\nLine two"
    assert cardrules.plain_value({"a": "x", "b": ["y", "z"]}) == "x\n\ny\n\nz"


def test_card_problems_refuses_raw_data():
    assert cardrules.raw_data_problems('Answer {"draft": "Hi"}') == ["a JSON object"]
    assert cardrules.raw_data_problems("Hi\\nthere") == ["a literal \\n"]
    assert cardrules.raw_data_problems(telegram.QUOTE_START + "open") == ["an unbalanced quote block"]
    assert "raw data" in askcard.card_problems('Reply to Dana Lee about the rating\n\n{"draft": "Hi"}')


def test_text_is_shortened_only_at_a_sentence_or_word_end():
    text = "The first sentence is here. The second one runs on for a while longer than that."
    assert cardrules.shorten(text, 40) == ("The first sentence is here. …", True)
    assert cardrules.shorten("alpha beta gamma delta", 15) == ("alpha beta…", True)
    assert cardrules.shorten("short", 40) == ("short", False)


@pytest.mark.parametrize("header,why", [
    ("Answer Fw: Q3 numbers about their", "ends on a function word"),
    ("Draft the reply to Dana about the", "ends on a function word"),
    ("Answer Fw: Q3 numbers from the deal team", "a subject line or file name where a person belongs"),
    ("Email budget.xlsx to the finance team now", "a subject line or file name where a person belongs")])
def test_the_header_rule_refuses_dangling_words_and_subjects_where_a_person_belongs(header, why):
    assert cardrules.header_problem(header) == why


def test_reply_headers():
    assert cardrules.reply_header("Priya Shah", "Fw: Re: Q3 numbers") == "Reply to Priya Shah about Q3 numbers"
    assert cardrules.reply_header("", "Re: Q3 numbers") == "Reply on Q3 numbers"
    assert cardrules.reply_header("", "Re: Budget") == "Reply on the Budget thread"
    assert cardrules.reply_header("", "Re: The quarterly numbers for the Harbor deal") == \
        "Reply on The quarterly numbers for the Harbor deal"
    assert cardrules.reply_header("Fw: Q3 numbers", "Fw: Q3 numbers") == "Reply on Q3 numbers"
    long = cardrules.reply_header("Priya Shah", "Re: notes from the meeting about the plan for the next quarter of")
    assert cardrules.header_problem(long) == "" and len(long.split()) <= cardrules.HEADER_MAX_WORDS


def test_the_plain_card_never_puts_a_subject_where_a_person_belongs():
    facts = {"source": "deal_tasks", "from": "Fw: Q3 numbers", "subject": "Fw: Q3 numbers",
             "says": '{"draft": "Hi Priya"}', "asks_owner_directly": True}
    e = {"source": "deal_tasks", "item": {**DEAL_ITEM}, "ref": "deal_tasks:t-9", "facts": facts, "verdict": {},
         "response": {"to": ["Priya Shah"], "cc": [], "subject": "Re: Q3 numbers",
                      "body": "Hi Priya,\n\nThanks, we will check the revenue line by Thursday.\n\nBest,\nSam"}}
    offer = sg.plain_offer(e)
    assert offer["title"] == "Reply on Q3 numbers"
    assert offer["writes"] == ["send"] and offer["needs"] == "yes"
    assert not any("'s message" in s or "Fw:" in s for s in offer["plan"])


# ---------------------------------------------------------------------------------------------
# the original, read by code
# ---------------------------------------------------------------------------------------------

def test_an_email_is_read_by_its_id_with_its_thread_newest_first(monkeypatch):
    monkeypatch.setattr(prepare, "account_for", lambda item: ("example-google", "sam@example.com"))
    calls = []

    async def reader(tool, args):
        calls.append(tool.rsplit("__", 1)[-1])
        if tool.endswith("get_gmail_messages_content_batch"):
            return json.dumps([{"id": "m-2", "thread_id": "t-1", "from": "Dana Lee <dana@example.com>",
                                "to": "Sam Ortiz <sam@example.com>", "cc": "Ann Cole <ann@example.com>",
                                "date": "Tue, 8 Dec 2026 12:05:00 -0500", "subject": "Re: Vendor rating",
                                "body": "Could we rate vendors?"}])
        if tool.endswith("get_gmail_thread_content"):
            return json.dumps([{"id": "m-1", "from": "Sam Ortiz <sam@example.com>", "subject": "Vendor rating",
                                "date": "Mon, 7 Dec 2026", "body": "First note."},
                               {"id": "m-15", "from": "Ann Cole <ann@example.com>", "subject": "Re: Vendor rating",
                                "date": "Mon, 7 Dec 2026", "body": "Second note."},
                               {"id": "m-2", "from": "Dana Lee <dana@example.com>", "body": "Could we rate vendors?"}])
        raise AssertionError(tool)
    item = {"key": "example-google:m-2", "title": "Re: Vendor rating", "detail": "Dana Lee <dana@example.com>"}
    att = asyncio.run(originals.read("mail", item, reader=reader))
    assert calls == ["get_gmail_messages_content_batch", "get_gmail_thread_content"]
    text = att["text"]
    assert text.startswith("From: Dana Lee <dana@example.com>\nTo: Sam Ortiz <sam@example.com>\n"
                           "Cc: Ann Cole <ann@example.com>\nDate: Tue, Dec 8, 12:05 PM\n"
                           "Subject: Re: Vendor rating\n\nCould we rate vendors?")
    assert text.index("Second note.") < text.index("First note.")
    assert att["name"] == "Original email" and not att.get("missing")


def test_an_email_not_found_by_id_is_searched_by_subject_and_sender(monkeypatch):
    monkeypatch.setattr(prepare, "account_for", lambda item: ("example-google", "sam@example.com"))
    asked = []

    async def reader(tool, args):
        asked.append((tool.rsplit("__", 1)[-1], args.get("query") or args.get("message_ids")))
        if tool.endswith("search_gmail_messages"):
            return json.dumps([{"id": "m-9"}])
        if tool.endswith("get_gmail_messages_content_batch") and args["message_ids"] == ["m-9"]:
            return json.dumps([{"id": "m-9", "from": "Dana Lee <dana@example.com>", "subject": "Re: Vendor rating",
                                "body": "Found by search."}])
        if tool.endswith("get_gmail_messages_content_batch"):
            raise RuntimeError("gone")
        raise AssertionError(tool)
    item = {"key": "example-google:m-2", "title": "Re: Vendor rating", "detail": "Dana Lee <dana@example.com>"}
    att = asyncio.run(originals.read("mail", item, reader=reader))
    assert asked[1] == ("search_gmail_messages", 'subject:"Vendor rating" from:dana@example.com')
    assert "Found by search." in att["text"]


def test_an_email_that_cannot_be_read_says_so_and_logs_why(monkeypatch, caplog):
    monkeypatch.setattr(prepare, "account_for", lambda item: ("example-google", "sam@example.com"))

    async def reader(tool, args):
        raise RuntimeError("down")
    item = {"key": "example-google:m-2", "title": "Re: Vendor rating", "detail": "Dana Lee <dana@example.com>"}
    with caplog.at_level("WARNING"):
        att = asyncio.run(originals.read("mail", item, reader=reader))
    assert att["missing"] and originals.lines([att]) == ["📎 Original email could not be read"]
    assert "the original could not be read" in caplog.text


def test_a_deal_team_email_falls_back_to_a_search_of_the_connected_mailbox():
    async def reader(tool, args):
        if tool.endswith("__deal_emails"):
            return json.dumps({"emails": []})
        if tool.endswith("__source_messages"):
            assert args == {"vendor": "outlook", "query": "Q3 numbers", "limit": 5}
            return json.dumps({"result": {"items": [{"subject": "FW: Q3 numbers", "sender": "Priya Shah <priya@example.com>",
                                                     "toRecipients": [{"emailAddress": {"name": "Lee Park",
                                                                                        "address": "lee@example.com"}}],
                                                     "bodyPreview": "Forwarding the numbers."}]}})
        raise AssertionError(tool)
    att = asyncio.run(originals.read("deal_tasks", DEAL_ITEM, reader=reader))
    assert att["facts"]["from"] == "Priya Shah" and att["facts"]["to"] == ["lee@example.com"]
    assert "Forwarding the numbers." in att["text"]


def test_a_chat_original_is_the_message_and_the_five_before_it():
    msgs = [{"sender": "Ann", "text": f"message {i}"} for i in range(8)]
    att = originals.chat_original("telegram", {"key": "c:1", "messages": msgs})
    assert att["text"].splitlines() == [f"Ann: message {i}" for i in range(2, 8)]


# ---------------------------------------------------------------------------------------------
# deal-team reply tasks: where the email lives, and whose thread it is
# ---------------------------------------------------------------------------------------------

def test_deal_team_facts_come_from_the_email_not_the_subject(monkeypatch):
    facts = deal_offer(monkeypatch)
    assert facts["from"] == "Priya Shah" and facts["subject"] == "Q3 numbers"
    assert facts["mail"] == {"vendor": "outlook", "link": "https://mail.example.com/?id=1"}
    assert facts["mailbox"] == "Lee Park" and facts["to_owner"] is False
    assert facts["proposed_draft"].startswith("Hi Priya,\n\nThanks")


def test_a_deal_team_reply_whose_email_could_not_be_read_names_nobody_and_says_so(monkeypatch):
    monkeypatch.setattr(originals, "owner_addresses", lambda store=None: {"sam@example.com"})

    async def down(tool, args):
        raise RuntimeError("down")
    att = asyncio.run(originals.read("deal_tasks", DEAL_ITEM, reader=down))
    assert att["missing"]
    facts = sg.item_facts(None, "deal_tasks", DEAL_ITEM, ref="deal_tasks:t-9", content="")
    assert facts["from"] == "" and "to_owner" not in facts         # unknown: decided as today
    e = {"source": "deal_tasks", "item": DEAL_ITEM, "ref": "deal_tasks:t-9", "facts": facts, "verdict": {}}
    offer = sg.fit_offer("deal_tasks", DEAL_ITEM, facts, sg.plain_offer(e))
    assert offer["title"] == "Reply on Q3 numbers"
    asyncio.run(sg.with_attachments(SimpleNamespace(store=None), offer))
    rest, markup, _full, _ = askcard.suggestion_card(sg.offer_record(offer), 45, "telegram")
    assert "Could not be shown: the rest of it" in shown(rest) and labels(markup)[0][0] == "Draft"
    assert "📎" not in shown(rest)
    # It names nobody as its sender: the one check refuses it as a reply suggestion (gate/cardspec.py reply rules), so
    # it never reaches him as it is.
    reply = cardspec._offer_reply(sg.offer_record(offer))
    assert any("sender" in p for p in cardspec.reply_problems("email offer", rest, reply))


def test_a_thread_in_someone_elses_mailbox_is_ignored_by_rule(monkeypatch):
    facts = deal_offer(monkeypatch)
    got = asyncio.run(arrive.route_item(facts, source="deal_tasks"))
    assert (got["route"], got["by"], got["why"]) == ("ignore", "rule", "a thread in someone else's mailbox")


def test_a_thread_to_him_goes_on(monkeypatch):
    facts = deal_offer(monkeypatch, to="sam@example.com")
    assert facts["to_owner"] is True
    got = asyncio.run(arrive.route_item(facts, source="deal_tasks"))
    assert got["route"] == "suggested"


def test_the_deal_tasks_row_carries_what_the_reading_needs():
    from inkbox_claude.gate import feedspecs
    spec = feedspecs.by_name()["deal_tasks"]
    row = {"key": "t-9", "kind": "reply", "verb": "Draft reply", "state": "open", "subject": "Fw: Q3 numbers",
           "when": "2026-12-08T15:00:00Z", "ask": "Draft the reply.", "deal": {"name": "Harbor", "slug": "harbor"},
           "company": "Harbor Freight", "source": "outlook", "route": "https://mail.example.com/?id=1",
           "proposal": PROPOSAL, "vendor": "outlook", "worker": "drafter"}
    item = feedspecs.items_from(spec, json.dumps({"rows": [row]}), 1765206000.0)[0]
    assert item["task_kind"] == "reply" and item["deal_slug"] == "harbor" and item["mail_vendor"] == "outlook"
    assert item["mail_subject"] == "Fw: Q3 numbers" and item["proposal"] == PROPOSAL
    # Its proposal is shown as text (the application's proposed reply), never as raw JSON.
    assert item["gist"].startswith("Hi Priya, Thanks for sending") and "{" not in item["gist"]
    assert "subject" not in spec.from_f and "from" not in item       # a reply row is never named by its subject
    assert {"mcp__" + spec.server + "__deal_emails", "mcp__" + spec.server + "__source_messages"} <= feedspecs.read_tools()


def test_the_prepared_run_is_told_where_a_deal_team_email_lives():
    text = prepare.prompt_for("deal_tasks", DEAL_ITEM, "Draft the reply", kind="reply", ready=True,
                              original=originals.for_prompt(originals.original("email", "From: Priya")))
    assert "deal-team application's connected mailbox" in text and "check and improve that draft" in text
    assert "THE ORIGINAL" in text and "From: Priya" in text
    assert "deal-team application's connected mailbox, read through that application's tools" in arrive.SYSTEM


def test_an_item_about_his_own_mailbox_gets_its_read_scope(monkeypatch):
    from inkbox_claude.gate import feedspecs
    monkeypatch.setattr(feedspecs, "MAIL_ACCOUNTS", [{"server": "example-google", "system": "example_google",
                                                      "account": "owner"}])
    monkeypatch.setattr(prepare, "_SERVER_SYSTEMS", {})
    from inkbox_claude.gate.scopes import SCOPE_SYSTEM
    monkeypatch.setitem(SCOPE_SYSTEM, "example_google_read", "example_google")
    from inkbox_claude.gate import scopes
    monkeypatch.setitem(scopes.SCOPES, "example_google_read", {"tools": []})
    got = prepare.scopes_for("deal_tasks", {"key": "deal_tasks:t-9", "mail": {"server": "example-google"}})
    assert "example_google_read" in got
