"""The one table of channels (gate/channels.py) and everything that must read it: the cards, the check of every card,
the drafted response and the system prompt of whatever writes it.

The owner, 2026-12-24, of a card about a Telegram message headed "Original email" over a From / To / Date block, with raw
timestamps, a Subject and a "Best," sign-off: "this is telegram. so original email is wrong", "this is email format, not
telegram format", "if it's an email it needs a subject otherwise it doesn't". Invented people only."""
from __future__ import annotations

import asyncio
import json
import re
import time
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (arrive, askcard, cardspec, channels, emailcard, feedspecs, originals, outcomes, ownertext,
                                prepare, replydraft, suggestions as sg, writekinds)

CHATS = [c for c in channels.CHANNELS.values() if channels.is_chat(c)]
MAILS = [c for c in channels.CHANNELS.values() if not channels.is_chat(c)]
B, E = telegram.BOLD


# -- the table --------------------------------------------------------------------------------------------------

def test_every_channel_the_system_knows_has_an_entry():
    from inkbox_claude.console import api
    known = set(ownertext.SURFACE) | set(outcomes.SURFACE_WORDS) | set(outcomes._SURFACE_ALIASES.values()) | set(
        askcard._SURFACE) | (set(api._SURFACE_WORDS) - {"text", "session"})
    assert known <= set(channels.CHANNELS), known - set(channels.CHANNELS)


def test_every_source_that_brings_messages_has_a_channel():
    for name, _title, group, icon, _conn in feedspecs.catalog():
        if feedspecs.is_own_act(name):
            continue
        spec = feedspecs.by_name().get(name)
        if group in ("Mail", "Chats") or icon == "chat" or (spec is not None and spec.name_f):
            assert channels.for_source(name) is not None, name
    for name in prepare.MAIL_SOURCES:
        assert channels.for_source(name) is channels.EMAIL
    for name in prepare.CHAT_SOURCES:
        assert channels.is_chat(channels.for_source(name)), name
    assert channels.for_source("cobalt_chat").key == channels.for_source("telegram").key == "telegram"
    assert channels.for_source("mac_messages").key == "imessage"
    assert channels.for_source("coursework") is None        # not a message from anyone


@pytest.mark.parametrize("ch", channels.CHANNELS.values(), ids=lambda c: c.key)
def test_an_entry_does_not_contradict_itself(ch):
    assert set(ch.draft_must) <= set(ch.draft) and not set(ch.draft) & set(ch.draft_never)
    assert set(ch.original_must) <= set(ch.original) and set(ch.draft + ch.original + ch.draft_never) <= set(channels.FIELDS)
    assert ch.talk == (not ch.original) and ch.answer in writekinds.WOULD
    assert ch.has_subject == ("Subject" in ch.draft_must) == ch.greeting == bool(ch.signoff) == (not ch.talk)


def test_email_keeps_its_whole_form():
    e = channels.EMAIL
    assert (e.thing, e.signoff, e.greeting) == ("email", "Best,", True)
    assert cardspec.ORIGINAL == "Original email" and cardspec.HEADERS == ("From", "To", "Cc", "Date", "Subject")
    assert cardspec.DRAFT_HEADERS == ("From", "To", "Cc", "Subject") and cardspec.ORIGINAL_MUST == ("From", "To")
    assert "Subject" in e.draft_must and "To" in e.draft_must and emailcard.HEADERS == cardspec.HEADERS


def test_the_channel_is_the_records_own_field_never_its_words():
    item = {"title": "Dana: this email about the email", "channel": "sms"}
    assert channels.of("telegram", item).key == "sms"
    assert channels.of("telegram", {"title": "Dana: Subject: an email"}).key == "telegram"
    assert channels.of(mode="whatsapp").key == "whatsapp" and channels.of("mail", {}).key == "email"


# -- a drafted response ------------------------------------------------------------------------------------------

LETTER = {"to": ["Dana Reyes"], "cc": [], "subject": "Re: the notes", "body": "Hi Dana,\n\nI shared the notes just now.\n\nBest,\nSam"}
CHAT = {"to": ["Dana Reyes"], "cc": [], "subject": "", "body": "Shared it just now"}


@pytest.mark.parametrize("ch", CHATS, ids=lambda c: c.key)
def test_an_emails_form_is_refused_on_a_chat_and_a_chats_holds(ch):
    said = " ".join(channels.form_problems(ch, {**LETTER, "cc": ["Lee Park"]}))
    for what in ("subject must be empty", "cc must be empty", "greeting", "sign-off"):
        assert what in said, what
    assert channels.form_problems(ch, CHAT) == [] == replydraft.problems({**CHAT, "body": "Yes, sent"}, channel=ch)
    fitted = channels.fit(ch, {**LETTER, "cc": ["Lee Park"]})
    assert fitted["body"] == "I shared the notes just now." and channels.form_problems(ch, fitted) == []


@pytest.mark.parametrize("ch", MAILS, ids=lambda c: c.key)
def test_an_email_needs_its_subject_and_is_never_changed(ch):
    assert channels.form_problems(ch, LETTER) == [] and channels.fit(ch, LETTER) == LETTER
    assert "subject is missing" in " ".join(channels.form_problems(ch, {**LETTER, "subject": ""}))


@pytest.mark.parametrize("body", ["hey sounds good, sending it now", "Hi res copy is on its way", "Dear me, what a day",
                                  "thanks for that\nI will send it tonight", "The best one is the second"])
def test_plain_chat_words_are_not_a_greeting_or_a_sign_off(body):
    assert not channels.has_greeting(body) and not channels.has_signoff(body)


# -- the system prompt -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ch", channels.CHANNELS.values(), ids=lambda c: c.key)
def test_the_draft_writers_system_prompt_carries_the_form_of_the_channel(ch):
    seen = []

    async def ask(system, prompt):
        seen.append((system, prompt))
        return json.dumps({"response": LETTER if ch.has_subject else CHAT})
    got = asyncio.run(replydraft.direct({"from": "Dana Reyes", "words": "can you share it?", "channel": ch.key}, ask=ask))
    system, prompt = seen[0]
    assert got and system == replydraft.direct_system(ch) and channels.form(ch) in system and channels.form(ch) not in prompt
    if ch.has_subject:
        assert "a subject" in channels.form(ch) and "a greeting" in channels.form(ch) and 'sign-off "Best,"' in channels.form(ch)
        assert "ending Best," in system
    else:
        for no in ("no subject", "no cc", "no greeting", "no sign-off"):
            assert no in channels.form(ch)
        assert "Best," not in system and "Re: " not in system and "sent or copied" not in system


def test_the_direct_draft_refuses_an_email_for_a_chat():
    async def ask(system, prompt):
        return json.dumps({"response": LETTER})
    assert asyncio.run(replydraft.direct({"words": "can you share it?", "channel": "telegram"}, ask=ask)) is None
    assert asyncio.run(replydraft.direct({"words": "can you share it?"}, ask=ask))["subject"] == "Re: the notes"


def test_the_steps_that_read_arriving_items_carry_the_form_of_every_channel_items_come_by():
    for system in (arrive.SYSTEM, sg.SYSTEM):
        for name in ("cobalt_mail", "cobalt_chat", "mac_messages"):
            line = next(ln for ln in system.split("\n") if ln.startswith("- items from ") and name in ln)
            assert channels.form(channels.for_source(name)) in line


def test_the_writer_is_told_the_channel_by_the_facts_and_by_the_original():
    assert replydraft.email_of_facts({"source": "cobalt_chat", "says": "x"})["channel"] == "telegram"
    assert "channel" not in replydraft.email_of_facts({"source": "mail", "says": "x"})
    att = originals.chat_original("cobalt_chat", {"key": "1:2", "title": "Dana Reyes: hello there", "when": ""})
    assert replydraft.email_of_original(att, {})["channel"] == "telegram"


# -- the cards ----------------------------------------------------------------------------------------------------

def _iso(minutes):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(1797370000 + 60 * minutes))


RUN = {"key": "5847:10-13", "when": _iso(2), "detail": "Dana Reyes", "title": "Dana Reyes: a / b", "messages": [
    {"sender": "Dana Reyes", "text": "please remind Sam to share the field notes", "when": _iso(0)},
    {"sender": "Dana Reyes", "text": "Thank you", "when": _iso(1)},
    {"sender": "Dana Reyes", "text": "did the 2026-12-01T10:00:00Z export work?", "when": _iso(2)}]}


def offer_request(source, item, resp):
    """A reply offered on an arriving item, through the real path an offer takes (suggestions)."""
    ref = f"{source}:{item['key']}"
    fact = {"key": ref, "source": source, "from": "Dana Reyes", "when": item["when"], "subject": item.get("subject") or "",
            "says": "please remind Sam to share the field notes"}
    offer = {**_offer(ref, resp), "from_items": [{"source": source, "item": item}], "sources": [fact]}
    asyncio.run(sg.with_attachments(SimpleNamespace(store=None), offer))
    return SimpleNamespace(id=7, state="suggested", summary="Suggestion: answer Dana", mode="imessage", sender="", chat_id="o",
                           sender_name="", created_at=0, original_message="", status={
                               "suggestion_id": 7, "from_items": offer["from_items"], sg.OFFER_KEY: sg.offer_record(offer)})


def _offer(ref, resp):
    return {"kind": "reply", "thing": "message", "title": "Answer Dana Reyes about the export", "would_do": "Answer Dana.",
            "text": "Answer Dana.", "task": "Answer Dana about the export.", "plan": [], "refs": [ref], "rests_on": [ref],
            "from": "Dana Reyes", "asked": "did it work", "why": "Dana asked", "why_now": "Dana asked", "needs": "yes",
            "writes": ["send"], "response": replydraft.clean(resp)}


@pytest.fixture(autouse=True)
def _folder(monkeypatch, tmp_path):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    originals._CACHE.clear()


def shown(req):
    text, buttons, _full, _files = askcard.offer_card("Answer Dana.", 7, "telegram", req=req)
    return text, buttons, telegram.visible(text)


def verdict(req, text, buttons):
    return cardspec.validate(cardspec.kind_of(req), text, buttons, [], reply=cardspec.reply_of(None, req),
                             task=cardspec.task_data(None, req))


def test_a_chat_card_is_in_its_channels_form():
    req = offer_request("cobalt_chat", RUN, LETTER)          # even when a model drafted it as an email
    text, buttons, vis = shown(req)
    assert re.search(r"\n↩ Dana Reyes · Telegram · .*\d:\d\d [AP]M\n", vis)
    body = vis.split("Original message\n", 1)[1]
    lines = body.split("\n\n")[0].split("\n")
    assert [re.sub(r"(?:[A-Z][a-z]{2} \d+/\d+ )?\d+:\d\d [AP]M", "T", x) for x in lines] == [
        "Dana Reyes, T: please remind Sam to share the field notes", "Dana Reyes, T: Thank you",
        "Dana Reyes, T: did the 2026-12-01T10:00:00Z export work?"]          # her own words keep what she wrote
    assert "I would send\nTo: Dana Reyes\nOn: Telegram\n\nMessage: I shared the notes just now." in vis
    for gone in ("Original email", "Subject:", "From:", "Date:", "Hi Dana", "Best,", "+00:00"):
        assert gone not in vis, gone
    assert verdict(req, text, buttons) == []
    assert cardspec.checked(None, req, text, buttons)[0] == text


def test_a_two_word_chat_answer_is_a_card():
    req = offer_request("cobalt_chat", RUN, {**CHAT, "body": "Yes, sent"})
    text, buttons, vis = shown(req)
    assert "On: Telegram\n\nMessage: Yes, sent" in vis and verdict(req, text, buttons) == []


def test_what_a_chat_draft_still_needs_is_said_on_its_card():
    req = offer_request("cobalt_chat", RUN, {**CHAT, "body": "Here is the map key: [the map service key]"})
    text, buttons, vis = shown(req)
    assert "Note: Left blank: the map service key" in vis and verdict(req, text, buttons) == []


def test_a_group_is_named_on_the_source_line():
    _t, _b, vis = shown(offer_request("cobalt_chat", {**RUN, "detail": "Lakeside crew\nLee: ok"}, CHAT))
    assert "\n↩ Dana Reyes · Lakeside crew · " in vis


MAIL_ITEM = {"key": "marlow-drive:m-1", "title": "Field notes", "subject": "Field notes", "detail": "Dana Reyes <dana@example.org>",
             "when": _iso(0), "from_address": "dana@example.org"}


def test_an_email_card_keeps_its_form(monkeypatch):
    async def read(source, item, **kw):
        return originals.email_original(originals.email_of({
            "from": "Dana Reyes <dana@example.org>", "to": "sam@example.org", "subject": "Field notes", "date": _iso(0),
            "body": "Can you share the field notes?"}), [], title="Field notes", when=_iso(0))
    monkeypatch.setattr(originals, "read", read)
    req = offer_request("mail", MAIL_ITEM, {**LETTER, "to": ["Dana Reyes <dana@example.org>"]})
    text, buttons, vis = shown(req)
    assert "Original email\nFrom: Dana Reyes <dana@example.org>\nTo: sam@example.org\nDate: " in vis
    assert "\nSubject: Field notes\n\nMessage: Can you share the field notes?" in vis and "Could not be shown" not in vis
    assert "↩ Dana Reyes · email · " in vis
    assert "I would reply\n" in vis and "\nSubject: Re: the notes\n" in vis
    assert "Hi Dana,\n\nI shared the notes just now.\n\nBest,\nSam" in vis
    assert verdict(req, text, buttons) == []
    gone = text.replace(f"{B}Subject:{E} Re: the notes\n", "")
    assert any("no 'Subject' line in the 'I would reply' block" in p for p in verdict(req, gone, buttons))


def _task(kind, ch):
    """The record of a card of this kind about a message on this channel, its text and its buttons, by the builder."""
    orig = cardspec.chat_original(ch, [{"sender": "Dana Reyes", "when": "2026-12-25T00:15:42+00:00", "text": "did it work?"}])
    data = {"kind": kind, "rid": 7, "actions": ["Answer Dana Reyes about the export"], "source": f"Dana Reyes · {ch.word} · 7:15 PM",
            "rests_on": True, "original": orig, "steps": [], "notes": [], "edit": True,
            "product": {"heading": writekinds.WOULD[ch.answer], "channel": ch.key, "body": "Yes, it did",
                        "lines": [(f, {"To": "Dana Reyes", "On": ch.shown_on}[f]) for f in ch.draft
                                  if {"To": "Dana Reyes", "On": ch.shown_on}[f]]},
            "writes": [{"label": "Send", "data": "ask:7:yes", "own": True}]}
    text, buttons, _full = cardspec.task_card(data, "telegram")
    return data, text, buttons


KINDS = [k for k in cardspec.SPECS if k not in (cardspec.ANSWER,)]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("ch", CHATS, ids=lambda c: c.key)
def test_every_kind_of_card_is_held_to_its_chat_channel(kind, ch):
    """Whatever kind of card it is, the channel's rules run: as built it breaks none, each broken form breaks its own."""
    data, text, buttons = _task(kind if kind in cardspec.CARD_TASK_KINDS else "suggestion", ch)

    def rules(t):
        found = cardspec.validate(kind, t, buttons, [], task=data)
        assert set(cardspec.channel_problems(telegram.visible(t).split("\n"), task=data)) <= set(found)
        return cardspec.channel_problems(telegram.visible(t).split("\n"), task=data)
    assert rules(text) == []
    whole = cardspec.validate(kind, text, buttons, [], task=data)
    if kind in cardspec.CARD_TASK_KINDS:
        assert whole == []
    elif cardspec.is_email_kind(kind):
        assert whole != []                       # a chat message is never a card about an email
    head = f"{B}Original {ch.thing}{E}"
    assert head in text
    assert any("labelled 'Original email'" in p for p in rules(text.replace(head, f"{B}Original email{E}")))
    mailed = text.replace(head + "\n", f"{head}\n{B}From:{E} Dana Reyes\n{B}To:{E} Sam\n{B}Date:{E} Thu, Dec 24, 7:18 PM\n\n")
    for field in ("From", "To", "Date"):
        assert any(f"a {field!r} line in the 'Original {ch.thing}' block" in p for p in rules(mailed)), field
    work = f"{B}I would send{E}\n"
    assert any("a 'Subject' line in the 'I would send' block" in p for p in rules(
        text.replace(work + f"{B}To:{E} Dana Reyes\n", work + f"{B}To:{E} Dana Reyes\n{B}Subject:{E} Re: it\n")))
    assert any("no 'To' line in the 'I would send' block" in p for p in rules(text.replace(f"{B}To:{E} Dana Reyes\n", "")))
    raw = re.sub(r"Dana Reyes, [^:]*\d:\d\d [AP]M:", "Dana Reyes (2026-12-25T00:15:42+00:00):", text)
    assert raw != text and any("raw timestamp" in p for p in rules(raw))


@pytest.mark.parametrize("kind", cardspec.EMAIL_KINDS)
def test_every_kind_of_email_card_is_held_to_an_emails_form(kind):
    data = {"kind": kind, "rid": 7, "header": "Reply to Dana Reyes about the field notes", "source": "Dana Reyes · email · 7:15 PM",
            "original": emailcard.message(frm="Dana Reyes <dana@example.org>", to="sam@example.org", date=_iso(0),
                                          subject="Field notes", body="Can you share them?"),
            "response": replydraft.as_message(LETTER), "steps": ["Read the email", "Wrote the reply"], "notes": [],
            "settled": "sent" if kind == "email settled" else "",
            "writes": [{"label": "Send", "data": "ask:7:yes"}]}
    text, buttons = cardspec.email_card(data)
    if not kind.startswith("email own"):
        assert cardspec.validate(kind, text, buttons, []) == []
    assert "Original email" in telegram.visible(text)
    bare = text.replace(f"{B}Subject:{E} Re: the notes\n", "")
    assert bare != text and any("no 'Subject' line" in p for p in cardspec.validate(kind, bare, buttons, []))
    on = text.replace(f"{B}Subject:{E} Re: the notes\n", f"{B}Subject:{E} Re: the notes\n{B}On:{E} Telegram\n")
    assert any("'On'" in p for p in cardspec.validate(kind, on, buttons, []))
    # An email that has no subject says so: the line is never missing.
    none, _ = cardspec.email_card({**data, "response": replydraft.as_message({**LETTER, "subject": ""})})
    assert "Subject: (no subject)" in telegram.visible(none)


def test_a_raw_time_is_refused_on_any_card_but_kept_in_someones_words():
    data, text, buttons = _task("ready", channels.CHANNELS["telegram"])
    bad = text.replace("Telegram · 7:15 PM", "Telegram · 2026-12-25T00:15:42+00:00")
    assert any("raw timestamp" in p for p in cardspec.validate("ready", bad, buttons, [], task=data))
    said = {**data, "product": {**data["product"], "body": "It ran at 2026-12-25T00:15:42+00:00"}}
    text, buttons, _ = cardspec.task_card(said)
    assert cardspec.validate("ready", text, buttons, [], task=said) == []
    heard = {**data, "original": cardspec.chat_original(channels.CHANNELS["telegram"], [
        {"sender": "Dana Reyes", "when": _iso(0), "text": "see the log\nlines after (2026-12-25T00:15:42+00:00) failed"}])}
    text, buttons, _ = cardspec.task_card(heard)
    assert cardspec.validate("ready", text, buttons, [], task=heard) == []


def test_a_card_already_waiting_is_laid_out_again_from_what_it_kept():
    att = originals.original("chat", f"Dana Reyes ({_iso(0)}): share the notes\nplease\nDana Reyes ({_iso(1)}): Thank you")
    orig = cardspec.original_of("cobalt_chat", {}, att, {"from": "Dana Reyes", "when": _iso(1)})
    assert [(w, t) for w, _when, t in orig["talk"]] == [("Dana Reyes", "share the notes\nplease"), ("Dana Reyes", "Thank you")]
    assert orig["channel"] == "telegram" and "T0" not in str(orig["talk"]) and "+00:00" not in str(orig["talk"])


def test_a_request_asked_by_email_is_an_email_on_its_card():
    from inkbox_claude.gate import approvalcard
    req = SimpleNamespace(subject="Field notes")
    orig = approvalcard._asked_by_email(req, "Dana Reyes", "7:15 PM", "Can you post them?")
    data = {**_task("held", channels.CHANNELS["telegram"])[0], "original": orig}
    text, buttons, _ = cardspec.task_card(data)
    vis = telegram.visible(text)
    assert "Original email\nFrom: Dana Reyes\nTo: " in vis and "\nSubject: Field notes\n\nMessage: Can you post them?" in vis
    assert cardspec.validate("held", text, buttons, [], task=data) == []


def test_the_replay_reader_reads_a_chat_line_as_the_original():
    from inkbox_claude.gate.replay import checks
    _data, text, _buttons = _task("held", channels.CHANNELS["telegram"])
    card = checks._laid_out(text)
    assert [w for _n, w in card["originals"][0]] == ["did it work?"] and card["other"] == []


def test_a_chat_message_without_who_said_it_is_refused():
    data, text, buttons = _task("ready", channels.CHANNELS["telegram"])
    bare = re.sub(rf"{B}Dana Reyes, [^{E}]*:{E} ", "", text)
    assert bare != text
    assert any("not shown as who, when and their words" in p for p in cardspec.validate("ready", bare, buttons, [], task=data))
    assert cardspec.validate("ready", text, buttons, []) == [] != cardspec.validate("ready", bare, buttons, [])
