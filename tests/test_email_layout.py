"""An email on a card is laid out like an email (gate/emailcard.py).

The owner, 2026-12-17, about a suggestion card that showed an arriving email as a subject line and one quoted
sentence: "i want the email formatted like an actual email with the to from subjects proper spacing all that shit."
Made-up people and addresses only; nothing is read from a real mailbox."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, cardspec, emailcard, originals, prepare, replydraft, suggestions as sg

ROW = {"id": "m-7", "thread_id": "t-7", "from": "Nora Vance <nora@example.com>",
       "to": "Sam Ortiz <sam@example.com>, Lee Park <lee@example.com>", "cc": "Ann Cole <ann@example.com>",
       "date": "Wed, 9 Dec 2026 17:37:00 -0500", "subject": "Re: Venue for the offsite",
       "body": "Hi Sam,\n\nThe hall on Pier 4 is free on the 9th. It holds forty people.\nParking is next door.\n\n"
               "Can you confirm by Friday?\n\nThanks,\nNora"}


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    originals._CACHE.clear()
    yield
    originals._CACHE.clear()


def msg(**over):
    return originals.card_message({**originals.email_of({**ROW, **over}), **({"body": over["body"]} if "body" in over
                                                                             else {})})


def test_every_header_on_its_own_line_and_the_paragraphs_kept_apart():
    text, cut = emailcard.render(msg())
    assert not cut
    assert text == ("From: Nora Vance <nora@example.com>\n"
                    "To: Sam Ortiz <sam@example.com>, Lee Park <lee@example.com>\n"
                    "Cc: Ann Cole <ann@example.com>\n"
                    "Date: Wed, Dec 9, 5:37 PM\n"
                    "Subject: Re: Venue for the offsite\n"
                    "\n"
                    "Hi Sam,\n"
                    "\n"
                    "The hall on Pier 4 is free on the 9th. It holds forty people.\n"
                    "Parking is next door.\n"
                    "\n"
                    "Can you confirm by Friday?\n"
                    "\n"
                    "Thanks,\n"
                    "Nora")


def test_no_cc_means_no_cc_line_and_nothing_is_invented():
    text, _ = emailcard.render(msg(cc=None))
    assert "Cc:" not in text
    bare = emailcard.message(frm="nora@example.com", body="Hello there.")
    assert emailcard.render(bare)[0] == "From: nora@example.com\n\nHello there."


def test_a_long_email_is_cut_at_a_paragraph_and_the_file_holds_all_of_it():
    paragraphs = [f"Paragraph {i}: " + "the venue details go on for a while here. " * 8 for i in range(30)]
    long = emailcard.message(frm=ROW["from"], to=ROW["to"], subject="Long one", body="\n\n".join(paragraphs))
    text, cut = emailcard.render(long, limit=1500)
    assert cut and len(text) <= 1500
    body = text.split("\n\n", 1)[1]
    shown = body.rsplit("\n\n", 1)[0]
    assert shown.endswith(paragraphs[shown.count("Paragraph ") - 1].strip())          # a whole paragraph, last
    assert text.endswith(emailcard.CUT_LINE)
    whole = emailcard.file_text(long)
    assert all(p.strip() in whole for p in paragraphs)


def test_a_thread_shows_its_newest_message_and_keeps_the_earlier_ones_on_record(monkeypatch):
    monkeypatch.setattr(prepare, "account_for", lambda item: ("example-google", "sam@example.com"))
    quoted = ROW["body"] + "\n\nOn Tue, Dec 16, 2026 at 9:00 AM Sam Ortiz <sam@example.com> wrote:\n> Any venue yet?"

    async def reader(tool, args):
        if tool.endswith("get_gmail_messages_content_batch"):
            return json.dumps([{**ROW, "body": quoted}])
        if tool.endswith("get_gmail_thread_content"):
            return json.dumps([{"id": "m-5", "from": "Sam Ortiz <sam@example.com>", "subject": "Venue for the offsite",
                                "date": "Mon, 15 Dec 2026 09:00:00 -0500", "body": "Any venue yet?"},
                               {"id": "m-6", "from": "Lee Park <lee@example.com>", "subject": "Re: Venue",
                                "date": "Tue, 16 Dec 2026 09:00:00 -0500", "body": "Asking around."},
                               {"id": "m-7", "from": ROW["from"], "body": quoted}])
        raise AssertionError(tool)
    att = asyncio.run(originals.read("mail", {"key": "example-google:m-7", "title": ROW["subject"]}, reader=reader))
    # On the card (gate/cardspec.py): the newest message, labelled, and no line pointing at a file (none is sent).
    resp = {"to": ["Nora Vance <nora@example.com>"], "cc": [], "subject": "Re: Venue", "body": "Hi Nora, thanks."}
    card, _ = cardspec.email_card({"kind": "email ready", "rid": 3, "header": "Reply to Nora Vance is ready",
                                   "source": "Nora Vance · email · 9:00 AM", "original": att["email"],
                                   "response": replydraft.as_message(resp), "steps": [], "notes": [], "writes": []},
                                  "imessage")
    assert "Any venue yet?" not in card and "Asking around." not in card and "attached file" not in card
    assert "Thanks,\nNora\n\nI would reply" in card
    whole = originals.text_of(att)
    assert "Any venue yet?" in whole and "Asking around." in whole
    assert whole.index("Asking around.") < whole.index("From: Sam Ortiz <sam@example.com>\nDate: Tue, Dec 15")


def test_a_draft_goes_out_from_the_sending_account_and_has_no_date():
    args = {"user_google_email": "sam@example.com", "to": "Nora Vance <nora@example.com>",
            "cc": "Ann Cole <ann@example.com>", "subject": "Re: Venue for the offsite",
            "body": "Hi Nora,\n\nYes, the 9th works. I will book the hall today.\n\nBest,\nSam"}
    text, _ = emailcard.render(emailcard.from_call(args), draft=True)
    assert text == ("From: sam@example.com\nTo: Nora Vance <nora@example.com>\nCc: Ann Cole <ann@example.com>\n"
                    "Subject: Re: Venue for the offsite\n\nHi Nora,\n\nYes, the 9th works. I will book the hall today."
                    "\n\nBest,\nSam")


def test_nothing_renders_as_one_run_on_block():
    text, _ = emailcard.render(msg())
    head, body = text.split("\n\n", 1)
    assert len(head.split("\n")) == 5 and body.count("\n\n") == 3


def test_on_telegram_the_email_is_plain_lines_with_bold_header_names():
    # No quoted or collapsible block (the owner, 2026-12-18: "i don't like these blue things in general").
    shown = emailcard.block(msg(), "telegram")
    assert telegram.QUOTE_START not in shown and telegram.QUOTE_END not in shown
    assert telegram.BOLD[0] + "From:" + telegram.BOLD[1] + " Nora Vance" in shown
    html = telegram.to_html(shown)
    assert html.startswith("<b>From:</b> Nora Vance &lt;nora@example.com&gt;") and "blockquote" not in html
    plain = emailcard.block(msg(), "imessage")
    assert plain == emailcard.render(msg())[0] and "**" not in plain and "{" not in plain


def test_replay_a_card_for_an_arriving_email_shows_the_whole_email_not_a_one_line_excerpt(monkeypatch):
    # The reported card: an arriving email's suggestion card showed its subject and one quoted sentence.
    monkeypatch.setattr(prepare, "account_for", lambda item: ("example-google", "sam@example.com"))

    async def reader(tool, args):
        if tool.endswith("get_gmail_messages_content_batch"):
            return json.dumps([{**ROW, "thread_id": ""}])
        raise AssertionError(tool)
    item = {"key": "example-google:m-7", "title": ROW["subject"], "detail": ROW["from"]}
    att = asyncio.run(originals.read("mail", item, reader=reader))
    offer = sg.structured({
        "title": "Reply to Nora Vance about Venue for the offsite", "text": "Nora asked to confirm the venue.",
        "task": "Draft a reply to Nora confirming the venue; send nothing.", "why": "Nora asked", "kind": "reply",
        "refs": ["mail:example-google:m-7"], "writes": ["send"],
        "plan": ["Read the email from Nora Vance", "Draft the reply confirming the hall for the 9th",
                 "Show you the draft here; nothing is sent without your yes"],
        "sources": [{"source": "mail", "from": "Nora Vance", "when": "2026-12-09T22:37:00+00:00"}],
        "response": {"to": ["Nora Vance <nora@example.com>"], "cc": [], "subject": "Re: Venue for the offsite",
                     "body": "Hi Nora,\n\nYes, the hall works for the 9th. Thanks for holding it.\n\nBest,\nSam"},
        "attachments": originals.stored([att], "replay")})
    rest, markup, _full, _ = askcard.suggestion_card(sg.offer_record(offer), 70, "telegram")
    text = telegram.visible(rest)
    for line in ("From: Nora Vance <nora@example.com>", "To: Sam Ortiz <sam@example.com>, Lee Park <lee@example.com>",
                 "Cc: Ann Cole <ann@example.com>", "Date: Wed, Dec 9, 5:37 PM", "Subject: Re: Venue for the offsite"):
        assert line + "\n" in text
    assert ROW["body"] in text                                   # the whole body, as written
    # Order: header, trigger line, the original email (labelled), the reply I would send (labelled); no steps at rest
    # (they stay in the record); no file line; the buttons name the write, then Edit and Skip.
    order = [text.index(x) for x in ("Suggested task: Reply to Nora Vance", "↩ Nora Vance",
                                     "Original email\nFrom: Nora", "I would reply\n")]
    assert order == sorted(order) and "📎" not in text and "What I would do" not in text
    assert [b["text"] for b in markup[0]] == ["Draft", "Edit", "Skip"]
    assert askcard.card_problems(rest, markup) == []


def test_an_access_card_that_ends_in_an_email_lays_it_out_like_one():
    ask = {"header": "Send the venue confirmation to Nora Vance", "source": "Nora Vance · email · Wed 12/9 5:37 PM",
           "plan": ["Read Nora Vance's email about the offsite", "Send the confirmation once you allow the mailbox"],
           "scopes": ["mail"], "write": {"action": "send", "target": "Nora Vance <nora@example.com>",
                                         "subject": "Re: Venue for the offsite",
                                         "content": "Hi Nora,\n\nThe 9th works.\n\nBest,\nSam", "attachments": []}}
    rest, _ = askcard.access_card(ask, where="imessage")
    assert "To: Nora Vance <nora@example.com>\nSubject: Re: Venue for the offsite\n\nHi Nora,\n\nThe 9th works." in rest
    assert "Date:" not in rest
