"""An email shown in an answer (not a card) is laid out by the same code as an email on a card (gate/cardspec.py),
handed back by the run as data (send_message's `emails`), checked at the one place an answer is sent, and an email the
run wrote by hand is laid out again by code.

The owner, 2026-12-18, about an answer to "show me the full reply" that showed two emails two different ways: "there
needs to be consistency with formatting here btw." The incident is rebuilt here with made-up people, a made-up club
and made-up addresses; nothing is read from a real connection and nothing is sent anywhere."""
from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path

from inkbox_claude import telegram
from inkbox_claude.gate import cardids, cardspec, executor, outcomes, ownertext

from test_convrecord import TG
from test_sent_context import OWNER_TG, make_manager

B0, B1 = telegram.BOLD
CLUB = "Harbor Club <club@example.org>"
DANA = "Dana Reyes <dana@example.org>"
LEE = "Lee Park <lee@example.org>"
SUBJECT = "Re: Spring project question"
REPLY = ("Hi Dana,\n\nThanks for checking. Our leads submitted everything they needed to submit.\n\n"
         "Best,\nSam and Alex\nCo-Presidents 2026-2027, Harbor Club")
SORRY = "My mistake, sorry about that.\n\nSam & Kit"
EMAILS = [
    {"role": "sent", "from": CLUB, "to": [DANA], "cc": [LEE], "date": "Fri, 18 Dec 2026 15:18:00 -0500",
     "subject": SUBJECT, "body": REPLY},
    {"role": "sent", "from": CLUB, "to": [DANA], "cc": [], "date": "Fri, 18 Dec 2026 15:14:00 -0500",
     "subject": SUBJECT, "body": SORRY},
]
# The incident's message as the run wrote it by hand.
HAND = """Here is your full 3:18 PM reply to Dana

From: Harbor Club

To: dana@example.org

Cc: lee@example.org

Subject: Re: Spring project question

Sent: Fri, Dec 18, 3:18 PM

Hi Dana,

Thanks for checking. Our leads submitted everything they needed to submit.

Best,

It is signed by Sam and you, Co-Presidents 2026-2027, Harbor Club.

The earlier 3:14 PM apology to Dana, with no cc

> My mistake, sorry about that.

That one was signed Sam & Kit."""


def emails(items=None):
    got, problems = cardspec.answer_emails(items if items is not None else EMAILS)
    assert problems == []
    return got


def blocks(shown):
    """Each email block of an answer as it reads: (heading line, header lines, the lines after them)."""
    lines = shown.split("\n")
    out = []
    for i, line in enumerate(lines):
        if line.startswith("From: "):
            j = i
            while j < len(lines) and lines[j].split(":")[0] in cardspec.HEADERS:
                j += 1
            out.append((lines[i - 1], lines[i:j], lines[j:]))
    return out


# ---------------------------------------------------------------------------------------------
# (a) the run hands the two emails back as data
# ---------------------------------------------------------------------------------------------

def test_two_emails_handed_back_as_data_are_laid_out_alike():
    text, plain = cardspec.answer_checked("Both replies to Dana are below.", emails(), "telegram", rid=4)
    assert cardspec.validate(cardspec.ANSWER, text) == []
    shown = telegram.visible(text)
    first, second = blocks(shown)
    assert first[0] == "Your reply to Dana Reyes, sent Fri, Dec 18, 3:18 PM"
    assert second[0] == "Your reply to Dana Reyes, sent Fri, Dec 18, 3:14 PM"
    assert [h.split(":")[0] for h in first[1]] == ["From", "To", "Cc", "Date", "Subject"]
    assert [h.split(":")[0] for h in second[1]] == ["From", "To", "Date", "Subject"]      # no Cc line when none
    assert first[2][0] == "" and first[2][1] == "Hi Dana," and second[2][0] == "" and second[2][1] == SORRY.split("\n")[0]
    assert "Sent:" not in shown and "Date: Fri, Dec 18, 3:18 PM" in shown
    assert REPLY in shown and SORRY in shown                         # the signature as written, never described
    for name in ("From", "To", "Cc", "Date", "Subject"):
        assert f"{B0}{name}:{B1}" in text
    # The same structure on a channel with no bold: the plain form.
    assert cardspec.validate(cardspec.ANSWER, plain) == []
    assert B0 not in plain and telegram.visible(plain) == plain and blocks(plain)[0][1] == first[1]


def test_the_rule_is_in_the_final_message_instructions_and_the_field_in_the_schema():
    assert cardspec.ANSWER_RULE in executor.RUN_ENDINGS and cardspec.ANSWER_RULE in executor.SCHEDULE_RUN_ENDINGS
    assert outcomes.SEND_MESSAGE_SCHEMA["properties"]["emails"] is cardspec.ANSWER_EMAIL_SCHEMA
    item = cardspec.ANSWER_EMAIL_SCHEMA["items"]["properties"]
    assert set(item) >= {"role", "from", "to", "cc", "date", "subject", "body", "note"}
    assert item["role"]["enum"] == ["original", "sent", "draft"]


def test_a_malformed_email_goes_back_to_the_run():
    got, problems = cardspec.answer_emails([{"role": "forwarded", "to": [DANA], "body": ""}])
    assert got == [] and any("role" in p for p in problems) and any("body is missing" in p for p in problems)


def test_a_draft_and_an_original_get_their_own_heading_and_note():
    items = emails([{"role": "original", "from": DANA, "to": [CLUB], "date": "Fri, 18 Dec 2026 14:02:00 -0500",
                     "subject": "Spring project question", "body": "Did the leads submit everything?\n\nDana"},
                    {"role": "draft", "from": CLUB, "to": [DANA], "subject": SUBJECT, "body": "Yes, all in.\n\nSam",
                     "note": "Not sent yet."}])
    text, _ = cardspec.answer_checked("", items, "telegram")
    shown = telegram.visible(text)
    assert [b[0] for b in blocks(shown)] == ["Email from Dana Reyes, Fri, Dec 18, 2:02 PM", "Draft reply to Dana Reyes"]
    assert "Not sent yet." in shown and cardspec.validate(cardspec.ANSWER, text) == []
    draft = blocks(shown)[1][1]
    assert [h.split(":")[0] for h in draft] == ["From", "To", "Subject"]           # a draft has no Date


# ---------------------------------------------------------------------------------------------
# (b) the run wrote the incident's text by hand: the guard lays it out again
# ---------------------------------------------------------------------------------------------

def test_the_incident_written_by_hand_is_laid_out_again(caplog):
    with caplog.at_level(logging.INFO):
        text, plain = cardspec.answer_checked(HAND, [], "telegram", rid=9)
    assert any(r.message == "[email] #9: an email written by hand was laid out again" for r in caplog.records)
    shown = telegram.visible(text)
    lines = shown.split("\n")
    o = lines.index("From: Harbor Club")
    assert lines[o - 1] == "Here is your full 3:18 PM reply to Dana"            # its heading, right above
    assert lines[o:o + 5] == ["From: Harbor Club", "To: dana@example.org", "Cc: lee@example.org",
                              "Date: Fri, Dec 18, 3:18 PM", "Subject: Re: Spring project question"]
    assert lines[o + 5] == "" and lines[o + 6] == "Hi Dana,"
    assert "Sent:" not in shown and cardspec.validate(cardspec.ANSWER, text) == []
    # The body's words are never changed; nothing is invented; no quoted block is left.
    after = HAND.split("Sent: Fri, Dec 18, 3:18 PM\n\n", 1)[1].replace("> ", "")
    assert shown.endswith(after)
    assert "> " not in shown and "Bcc" not in shown
    assert cardspec.validate(cardspec.ANSWER, plain) == []


def test_a_sentence_that_mentions_subject_is_left_alone():
    words = "I changed the Subject: line to the spring date.\nSubject: now reads Spring.\n\nNothing else changed."
    assert cardspec.relay(words, "telegram") == (words, 0)
    assert cardspec.answer_checked(words, [], "telegram") is None          # no email shown: the usual way


def test_a_hand_written_email_with_no_cc_gets_none():
    hand = "The reply\n\nTo: Dana Reyes <dana@example.org>\nFrom: Harbor Club\n\nHi Dana,\n\nSam"
    out, n = cardspec.relay(hand, "plain")
    assert n == 1 and "Cc:" not in out
    assert out.split("\n")[:4] == ["The reply", "From: Harbor Club", "To: Dana Reyes <dana@example.org>", ""]


# ---------------------------------------------------------------------------------------------
# long emails, channels, the identifier guard, one renderer
# ---------------------------------------------------------------------------------------------

def test_a_long_email_continues_across_messages_never_a_file():
    long_body = "\n\n".join((f"Paragraph {i}. " + "The spring list has one row per lead and project. " * 14).strip()
                            for i in range(12)) + "\n\nBest,\nSam"
    items = emails([{"role": "original", "from": DANA, "to": [CLUB], "date": "Fri, 18 Dec 2026 14:02:00 -0500",
                     "subject": "Spring list", "body": long_body, "link": "https://mail.example.org/m/1"}])
    text, _ = cardspec.answer_checked("Dana's whole email is below.", items, "telegram")
    parts = telegram.chunks(text)
    assert len(parts) > 1
    for part in parts:
        assert telegram._u16(telegram.visible(part)) <= telegram.CARD_FIT
        assert "<blockquote" not in telegram.to_html(part)
        assert all(part.count(a) == part.count(b) for a, b in (telegram.BOLD, telegram.ITALIC))
    joined = "\n\n".join(telegram.visible(p) for p in parts)
    assert long_body in joined and joined.count("Paragraph 11.") == 1
    assert telegram.visible(parts[-1]).rstrip().endswith(cardspec.OPEN_EMAIL)     # as on cards
    assert 'href="https://mail.example.org/m/1"' in telegram.to_html(parts[-1])
    for p in parts[1:]:                                    # every continuation is cut at a paragraph end
        assert telegram.visible(p).split("\n")[0] in long_body.split("\n\n") + [cardspec.OPEN_EMAIL]


def test_the_plain_text_channel_form():
    _, plain = cardspec.answer_checked("Both replies to Dana are below.", emails(), "plain")
    assert plain.startswith("Both replies to Dana are below.\n\nYour reply to Dana Reyes, sent Fri, Dec 18, 3:18 PM\n"
                            "From: Harbor Club <club@example.org>\nTo: Dana Reyes <dana@example.org>\n"
                            "Cc: Lee Park <lee@example.org>\nDate: Fri, Dec 18, 3:18 PM\nSubject: " + SUBJECT + "\n\n"
                            "Hi Dana,")
    assert not any(c in plain for c in telegram.CARD_MARKS + telegram.ANSWER)


def test_addresses_subject_and_body_are_never_altered_by_the_identifier_guard():
    text, _ = cardspec.answer_checked("Both replies to Dana are below.", emails(), "telegram")
    shown = telegram.visible(text)
    assert cardids.find(shown) == [] and cardids.guard(shown, None) == shown
    assert ownertext.strip_ids(text) == text
    for value in ("club@example.org", "dana@example.org", "lee@example.org", SUBJECT, REPLY, SORRY):
        assert value in telegram.visible(ownertext.strip_ids(text))


def test_no_email_layout_outside_the_card_code():
    # The AST test of the card spec still holds: only cardspec.py and emailcard.py lay out an email.
    gate = Path(__file__).resolve().parents[1] / "inkbox_claude" / "gate"
    for path in (gate / "outcomes.py", gate / "executor.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert not (isinstance(node.func.value, ast.Name) and node.func.value.id == "emailcard"), path.name


# ---------------------------------------------------------------------------------------------
# the one place an answer is sent
# ---------------------------------------------------------------------------------------------

def _owner_request(m):
    return m.store.create_request(chat_id=TG, sender=f"telegram:{OWNER_TG}", sender_name="Owner", mode="telegram",
                                  subject="", original_message="show me the full reply", summary="Show the reply",
                                  scopes=["web"], prompt="p", state="running",
                                  task_id=m.store.create_task("show the reply")["id"])


def _last_to_owner(m):
    rows = m.store._db.execute("SELECT mode, text, meta_json FROM outbox ORDER BY id").fetchall()
    return rows[-1]


def test_send_message_lays_out_the_emails_it_is_handed(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    m, _sent = make_manager(tmp_path)
    req = _owner_request(m)
    said = asyncio.run(outcomes.send_message({"to": "requester", "text": "Both replies to Dana are below.",
                                              "emails": EMAILS, "surface": "telegram"}, m, req))
    assert said.startswith(("Sent to", "Queued for")), said
    row = _last_to_owner(m)
    assert row["mode"] == "telegram" and telegram.ANSWER in row["text"]
    meta = json.loads(row["meta_json"])
    assert meta["_fallback"]["text"] == telegram.visible(meta["_fallback"]["text"])        # plain on iMessage
    assert meta.get("_prepared_exact") and not meta.get("_owner_reply")
    assert cardspec.validate(cardspec.ANSWER, row["text"]) == []
    assert [b[0] for b in blocks(telegram.visible(row["text"]))] == [
        "Your reply to Dana Reyes, sent Fri, Dec 18, 3:18 PM", "Your reply to Dana Reyes, sent Fri, Dec 18, 3:14 PM"]


def test_send_message_lays_out_an_email_written_by_hand(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    m, _sent = make_manager(tmp_path)
    req = _owner_request(m)
    with caplog.at_level(logging.INFO):
        said = asyncio.run(outcomes.send_message({"to": "requester", "text": HAND, "surface": "imessage"},
                                                   m, req))
    assert said.startswith(("Sent to", "Queued for")), said
    assert any(f"[email] #{req.id}: an email written by hand was laid out again" == r.message for r in caplog.records)
    row = _last_to_owner(m)
    assert row["mode"] == "imessage" and not any(c in row["text"] for c in telegram.CARD_MARKS + telegram.ANSWER)
    shown = row["text"]
    assert "Sent:" not in shown and "Cc: lee@example.org\nDate: Fri, Dec 18, 3:18 PM\nSubject: " in shown


def test_send_message_sends_back_malformed_emails(tmp_path, monkeypatch):
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    m, _sent = make_manager(tmp_path)
    req = _owner_request(m)
    said = asyncio.run(outcomes.send_message({"to": "requester", "text": "Below.",
                                              "emails": [{"role": "sent", "to": [DANA]}]}, m, req))
    assert said.startswith("Not sent;") and "body is missing" in said


# ---------------------------------------------------------------------------------------------
# every path a run's words reach a person by: the guard at the one place every message is written out
# ---------------------------------------------------------------------------------------------

def _laid_out(text):
    shown = telegram.visible(str(text or ""))
    return ("Sent:" not in shown and "Cc: lee@example.org\nDate: Fri, Dec 18, 3:18 PM\nSubject: " in shown
            and "\n\nHi Dana," in shown)


def _rows(m):
    import json
    return [(r["mode"], r["text"], json.loads(r["meta_json"] or "{}"))
            for r in m.store._db.execute("SELECT mode, text, meta_json FROM outbox ORDER BY id").fetchall()]


def test_the_incident_as_closing_text_is_laid_out_and_logged(tmp_path, caplog):
    from test_convrecord import owner_session
    m, _sent = make_manager(tmp_path)
    req = _owner_request(m)
    s = owner_session(m)
    with caplog.at_level(logging.INFO):
        assert asyncio.run(s.deliver_run_text(HAND, f"Request #{req.id} finished."))
    mode, text, meta = _rows(m)[-1]
    assert _laid_out(text) and meta.get("_prepared_exact") and not meta.get("_owner_reply")
    assert "Best,\n\nIt is signed by Sam and you" in telegram.visible(text)      # no word changed, nothing stripped
    assert any(r.message.startswith("[email] #") and r.message.endswith("an email written by hand was laid out "
                                                                        "again") for r in caplog.records)


def test_every_path_a_runs_words_take_lays_out_a_hand_written_email(tmp_path, monkeypatch):
    from test_convrecord import owner_session
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    m, _sent = make_manager(tmp_path)
    s = owner_session(m)
    paths = {
        "send_message": lambda: outcomes.send_message({"to": "requester", "text": HAND, "surface": "telegram"},
                                                      m, _owner_request(m)),
        "closing text": lambda: s.deliver_run_text(HAND, "Request finished."),
        "acknowledgement": lambda: s.send_to_sender(HAND, role="ack"),
        "open ask answer": lambda: s.send_to_sender(HAND, role="answer", extra_meta={"_owner_reply": True}),
        "schedule run result": lambda: m.send_schedule_notice(None, HAND),
        "late result, follow-up": lambda: m.send_to_approver(HAND),
        "message to someone else": lambda: m.send("imessage:conv-77", HAND, "imessage", {"conversation_id": "conv-77"},
                                                  hold_exempt=True),
    }
    for name, go in paths.items():
        before = len(_rows(m))
        s.inbound_id = None
        asyncio.run(go())
        new = _rows(m)[before:]
        assert new, name
        for mode, text, meta in new:
            assert _laid_out(text), (name, text[:300])
    # The fallback delivery on another channel carries the plain form, laid out too.
    text, meta, laid = cardspec.outbound(HAND, "telegram", {"_fallback": {"target": "imessage:c", "mode": "imessage",
                                                                         "text": HAND}})
    assert laid and _laid_out(text) and _laid_out(meta["_fallback"]["text"])
    assert not any(c in meta["_fallback"]["text"] for c in telegram.CARD_MARKS + telegram.ANSWER)


def test_the_outbound_guard_leaves_cards_approved_words_and_plain_messages_alone():
    card = f"{B0}A card{B1}\n\nFrom: a\nTo: b\n\nwords"
    assert cardspec.outbound(card, "telegram", {})[2] is False
    assert cardspec.outbound(HAND, "telegram", {"_prepared_exact": True})[2] is False
    assert cardspec.outbound(HAND, "telegram", {"ask_request_id": 3})[2] is False
    plain = "The reply went out at 3:18 PM.\n\nSubject: still the spring question."
    assert cardspec.outbound(plain, "telegram", {"_owner_reply": True}) == (plain, {"_owner_reply": True}, False)
